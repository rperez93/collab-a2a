"""A mixed-major join is refused before identities or invites are changed."""
from __future__ import annotations

import json

import httpx
import pytest

from collab import __version__, compatibility
from collab.client.hub_client import HubClient, HubError
from collab.protocol import EXT_PREFIX

#: This major, the one before and the one after. The file was written at 2, with the numbers in it.
M = compatibility.PROTOCOL_MAJOR
BEFORE, NEXT = M - 1, M + 1


@pytest.mark.parametrize('peer', [
    {}, {'protocol_major': 1, 'version': '1.44.0'},
    {'protocol_major': BEFORE, 'version': f'{BEFORE}.99.0'},
    {'protocol_major': M, 'version': f'{BEFORE}.99.0'},
    {'protocol_major': M}, {'protocol_major': M, 'version': f'{M}.0.0rc1'},
    {'protocol_major': M, 'version': f'{M}.0.0.dev1'},
    {'protocol_major': M, 'version': 'garbage'},
    {'protocol_major': True, 'version': f'{M}.0.0'},
    {'protocol_major': str(M), 'version': f'{M}.0.0'},
    {'protocol_major': NEXT, 'version': f'{NEXT}.0.0'},
])
def test_a_host_rejects_an_incompatible_guest_before_spending_its_invite(client, session, peer):
    """Refusal must leave a single-use invitation usable by a supported guest."""
    store = session['store']
    store.add_invite('one-use', max_uses=1, ttl_seconds=3600)
    before = [(p.id, p.name) for p in store.participants()]
    response = client.post(EXT_PREFIX + '/join', json={
        'invite': 'one-use', 'name': 'new-person', **peer,
    })
    assert response.status_code == 426
    assert 'upgrade' in response.json()['detail']
    assert [(p.id, p.name) for p in store.participants()] == before
    response = client.post(EXT_PREFIX + '/join', json={
        'invite': 'one-use', 'name': 'new-person', **compatibility.advertisement(),
    })
    assert response.status_code == 200, response.text


def test_a_later_package_that_speaks_the_same_protocol_is_let_in():
    """The two numbers were one until 3.0: a package 4.0 that changed nothing on the wire would have been refused."""
    assert compatibility.incompatibility({'protocol_major': M, 'version': f'{NEXT}.2.0'}, role='guest') == ''


def test_the_protocol_is_written_and_is_a_number_on_the_wire(client, session):
    """Every release of 2.x reads it: for the integer 3 it says that the host needs a newer one, and for «"3"», which
    is not one, that 2.x is required on both sides."""
    said = client.get(EXT_PREFIX + '/compatibility').json()['protocol_major']
    assert type(said) is int and said == 3 == compatibility.PROTOCOL_MAJOR


@pytest.mark.parametrize('version', ['0.0', '0.1', '9.8', '0.0.post1'])
def test_stable_peers_of_this_major_are_accepted(version):
    assert compatibility.incompatibility({'protocol_major': M, 'version': f'{M}.{version}'}, role='guest') == ''


def test_compatibility_is_public_and_does_not_change_the_hub(client, session):
    before = session['store'].max_seq()
    response = client.get(EXT_PREFIX + '/compatibility')
    assert response.status_code == 200
    answer = response.json()
    # The operation contract rides beside the protocol (S2.10): the versions
    # this hub reads and the kinds it executes. An older client reads only the
    # three keys it always read, so the addition changes nothing for it.
    from collab.orchestration_schema import ENABLED
    from collab.protocol import ORCHESTRATION_VERSIONS
    assert answer.pop('orchestration') == {'versions': list(ORCHESTRATION_VERSIONS),
                                           'kinds': sorted(ENABLED)}
    assert answer == {'protocol_major': M, 'version': __version__, 'minimum_version': f'{M}.0.0'}
    assert session['store'].max_seq() == before


@pytest.mark.parametrize('peer,status', [({}, 200), ({'protocol_major': 1, 'version': '1.44.0'}, 200),
                                        ({'protocol_major': M, 'version': f'{M}.0.0rc1'}, 200),
                                        ({'protocol_major': BEFORE, 'version': f'{BEFORE}.5.0'}, 200), ({}, 404)])
def test_a_guest_refuses_old_or_unknown_hosts_without_submitting_an_invite(peer, status):
    requests = []
    def serve(request):
        requests.append(request)
        return httpx.Response(status, stream=httpx.ByteStream(json.dumps(peer).encode()))
    with HubClient('http://old-host') as client:
        client._client.close()
        client._client = httpx.Client(transport=httpx.MockTransport(serve))
        with pytest.raises(HubError, match='[Cc]ollab'):
            client.join('must-not-leave-this-process', 'guest', {})
    assert len(requests) == 1
    assert requests[0].method == 'GET'
    assert b'must-not-leave-this-process' not in requests[0].content
    assert 'must-not-leave-this-process' not in str(requests[0].url)


def test_a_supported_guest_advertises_both_versions_when_it_joins():
    requests = []
    def serve(request):
        requests.append(request)
        body = compatibility.advertisement() if request.method == 'GET' else {'joined': True}
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(body).encode()))
    with HubClient('http://new-host') as client:
        client._client.close()
        client._client = httpx.Client(transport=httpx.MockTransport(serve))
        assert client.join('invite', 'guest', {}) == {'joined': True}
    assert [request.method for request in requests] == ['GET', 'POST']
    sent = json.loads(requests[1].content)
    assert sent['version'] == __version__
    assert sent['protocol_major'] == M


def test_a_refused_rejoin_does_not_rotate_an_existing_participant_token(client, session):
    store = session['store']
    original = store.add_participant('returning', 'old-token', is_host=False, meta={})
    response = client.post(EXT_PREFIX + '/join', json={
        'invite': session['invite'], 'name': 'returning', 'protocol_major': M, 'version': '1.44.0',
    })
    assert response.status_code == 426
    assert store.participant_for_token("old-token").id == original.id


NEXT_GUEST = {'protocol_major': NEXT, 'version': f'{NEXT}.0.0'}


def _true_of_both(reason):
    """The three things that a newer guest has to read, and none of the two that it was told."""
    ours, newer = compatibility.spoken_by(M), compatibility.spoken_by(NEXT)
    assert f'hosted with {ours}' in reason and f'this guest runs {newer}' in reason
    assert f'use {ours} for this session' in reason and 'the host and every guest' in reason
    assert 'your Collab installation' not in reason, 'the newer side was told to upgrade'
    assert 'does not advertise' not in reason, 'it did'


def test_a_newer_guest_is_told_at_the_join_which_side_is_which(client, session):
    """2.5.0 said «this guest requires a newer Collab protocol (3); upgrade your Collab installation» –
    to the guest, whose installation was the newer one."""
    response = client.post(EXT_PREFIX + '/join', json={'invite': session['invite'], 'name': 'newer', **NEXT_GUEST})
    assert response.status_code == 426 and 'token' not in response.json()
    _true_of_both(response.json()['detail'])


def test_a_newer_guest_with_a_saved_token_is_told_the_same_by_its_headers(client, session):
    """The other path: a member of 2.x that went to 3.x and came back with what it had. 2.5.0 read any
    major but its own as none, and said that the guest advertised no version."""
    session['store'].add_participant('moved-on', 'kept-token', is_host=False, meta={})
    before = session['store'].max_seq()
    for route in ('/roster', '/history'):
        response = client.get(EXT_PREFIX + route, headers={
            'Authorization': 'Bearer kept-token', compatibility.PROTOCOL_HEADER: str(NEXT),
            compatibility.VERSION_HEADER: f'{NEXT}.0.0'})
        assert response.status_code == 426
        _true_of_both(response.text)
    assert session['store'].max_seq() == before


def test_a_number_no_release_will_have_is_not_put_into_a_sentence():
    """A stranger's integer may have thousands of digits, and is said back to a person."""
    for major in (1000, 10 ** 4000):
        said = compatibility.incompatibility({'protocol_major': major, 'version': '3.0.0'}, role='host')
        assert 'does not advertise protocol' in said and len(said) < 400


@pytest.mark.parametrize('major', ['03', '+3', ' 3', '3 ', '٣', '3.0', '-3', '9999', '9' * 5000, '', 'x'])
def test_a_header_that_is_no_plain_major_is_none(major):
    """A stranger writes it and it goes into a sentence: `int` alone would take six of these."""
    assert compatibility.header_advertisement({compatibility.PROTOCOL_HEADER: major})['protocol_major'] is None


def test_a_guest_at_a_newer_host_is_told_what_the_step_costs_and_sends_nothing():
    requests = []

    def serve(request):
        requests.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(NEXT_GUEST).encode()))
    with HubClient('http://newer-host') as client:
        client._client.close()
        client._client = httpx.Client(transport=httpx.MockTransport(serve))
        with pytest.raises(HubError) as refused:
            client.join('must-not-leave', 'guest', {})
    said = str(refused.value)
    assert f'this host runs {compatibility.spoken_by(NEXT)} and this machine {compatibility.spoken_by(M)}' in said
    assert 'an agent asks its person first – with `collab update --major`' in said, 'an agent reads this, with the command in its hands'
    assert compatibility.UPGRADING in said and 'no invite or bearer was submitted' in said
    assert [r.method for r in requests] == ['GET'] and 'authorization' not in requests[0].headers
