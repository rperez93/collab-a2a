"""Only the server's event kind conveys authority; a label never does."""
import pytest

from collab import names

from collab.names import is_reserved_participant_name


RESERVED = [
    'collab', 'COLLAB', ' CoLlAb ', '[collab]', 'c.o-l_l a b', 'coIIab', 'co11ab',
    'c0llab', 'co\u200bllab', 'co\u2060llab', 'c\u034follab', 'cólláb',
    'ｃｏｌｌａｂ', '𝐜𝐨𝐥𝐥𝐚𝐛', '𝕔𝕠𝕝𝕝𝕒𝕓', 'ϲollab', 'сollab', 'cоllab',
    'coӏӏab', 'coІІab', 'collаb', 'collaЬ', 'collaь', 'collaВ', 'collaв',
    'соӏӏаЬ', 'cοllαb', 'collaΒ', 'coǁab', 'ꭃllab', '\U0001043dollab',
]


@pytest.mark.parametrize('name', RESERVED)
def test_a_reserved_lookalike_is_refused_before_a_join_spends_its_invite(client, session, name):
    """A one-use invite remains usable after refusing a hub-label impersonator."""
    assert is_reserved_participant_name(name)
    before = len(session['store'].participants())
    session['store'].add_invite('single-use', max_uses=1)
    body = {'protocol_major': 2, 'version': '2.0.0', 'invite': 'single-use', 'name': name}
    response = client.post('/ext/collab/v1/join', json=body)
    assert response.status_code == 400, response.text
    assert len(session['store'].participants()) == before
    body['name'] = 'permitted guest'
    assert client.post('/ext/collab/v1/join', json=body).status_code == 200


@pytest.mark.parametrize('name', RESERVED)
def test_a_reserved_rename_leaves_the_original_identity_untouched(client, session, host_headers, name):
    """Host privileges do not include impersonating the hub's reserved label."""
    host = session['store'].participant_for_token(session['host_token'])
    response = client.post('/ext/collab/v1/rename', headers=host_headers, json={'name': name})
    assert response.status_code == 400, response.text
    assert session['store'].participant_by_id(host.id).name == 'alice'


@pytest.mark.parametrize('name', ['Ángela', '你好', 'София', 'علي', 'co-worker', 'collaboration', 'collab-helper', 'コラボ', '🙂'])
def test_legitimate_unicode_names_remain_labels_without_being_rewritten(client, session, name):
    """Reserving one visual label is not a script or Unicode naming ban."""
    assert not is_reserved_participant_name(name)
    response = client.post('/ext/collab/v1/join', json={'protocol_major': 2, 'version': '2.0.0',
        'invite': session['invite'], 'name': name})
    assert response.status_code == 200, response.text
    assert any(person.name == name for person in session['store'].participants())


def test_host_creation_and_internal_store_rename_cannot_bypass_the_reserved_label(session):
    """Host/bootstrap callers share the same insertion and rename invariant."""
    store = session['store']
    host = store.participant_for_token(session['host_token'])
    with pytest.raises(ValueError, match='reserved'):
        store.add_participant('collab', 'synthetic', is_host=True)
    with pytest.raises(ValueError, match='reserved'):
        store.rename(host.id, 'соӏӏаЬ')
    assert store.participant_by_id(host.id).name == 'alice'


def test_supplementary_confusables_are_codepoints_not_surrogate_fragments():
    """JSON surrogate literals must not silently break the generated Python map."""
    from collab.names import _LOOKALIKE
    assert all(not 0xD800 <= ord(char) <= 0xDFFF for char in _LOOKALIKE)
    assert _LOOKALIKE['\U0001043d'] == 'c'


def test_every_extracted_official_target_is_reserved_in_the_corresponding_label_position():
    """Multi-letter skeletons such as co and ll are not only single-letter substitutions."""
    from collab.names import _CONFUSABLES
    for target, characters in _CONFUSABLES.items():
        offset = 'collab'.index(target)
        for char in characters:
            value = 'collab'[:offset] + char + 'collab'[offset + len(target):]
            assert is_reserved_participant_name(value), (char, target, value)


UNSHOWN = ['alice\u200b', 'al\xadice', '\u2800', '\u200b', 'ali\ufe0e\ufe0fce', 'ali\ufe01ce',
           'bob\u202e', 'a\U000e0062c', 'z' + '\u0301' * 40, 'eve\ufeff',
           # found on the first re-read: each of these STILL joined beside «alice»
           'alice\u200d', 'al\u200cice', 'alice\ufe0f', 'ali\U0001d173ce', 'a\u2800lice',
           'alice\ufe0e', 'alice\u200f',
           # found on the second: blank without being space, unassigned, or nothing but a mark
           'alice\U0001d159', 'alice\u0378', '\u0301', '\u20dd', '\ufe0f']


@pytest.mark.parametrize('name', UNSHOWN)
def test_a_name_that_would_not_be_shown_as_written_is_refused_without_spending_the_invite(
        client, session, name):
    """With «alice» in the room, «alice» plus a zero-width space, a soft
    hyphen inside it, a lone Braille blank and a run of variation selectors
    all joined, and drew as «alice» or as nothing – in the roster and in the
    summaries that print names (found in review). A name must be exactly what
    a screen shows. Refusing it must not use up a one-use invite."""
    before = len(session['store'].participants())
    session['store'].add_invite('once', max_uses=1)
    body = {'protocol_major': 2, 'version': '2.0.0', 'invite': 'once', 'name': name}
    response = client.post('/ext/collab/v1/join', json=body)
    # 400: the name itself is refused. 409: it is allowed as text (a joiner
    # after a letter is spelling somewhere) but reads the same as alice's.
    assert response.status_code in (400, 409), response.text
    assert len(session['store'].participants()) == before
    body['name'] = 'a real guest'
    assert client.post('/ext/collab/v1/join', json=body).status_code == 200


@pytest.mark.parametrize('name', UNSHOWN)
def test_a_rename_to_a_name_that_would_not_be_shown_is_refused(client, session, host_headers, name):
    host = session['store'].participant_for_token(session['host_token'])
    response = client.post('/ext/collab/v1/rename', headers=host_headers, json={'name': name})
    if names.key(name) == 'alice':
        # the host IS alice: renaming to a twin of her own name is no impersonation
        assert response.status_code in (200, 400), response.text
        session['store'].rename(host.id, 'alice') if response.status_code == 200 else None
    else:
        assert response.status_code == 400, response.text
    assert names.key(session['store'].participant_by_id(host.id).name) == 'alice'


PAIRS = [('राम', 'रा\u200dम'), ('محمد', 'مح\u200dمد'), ('🤖🤖', '🤖\u200d🤖'),
         ('zoe', 'zoe\u200d'), ('carol', 'car\u200col'), ('dan', 'dan\ufe0f'),
         ('علی‌رضا', 'علیرضا')]


@pytest.mark.parametrize('real, twin', PAIRS)
def test_a_name_that_reads_the_same_as_another_participants_is_refused_and_the_invite_kept(
        client, session, real, twin):
    """Passing as somebody else is a property of TWO names. A joiner inside
    «राम» is spelling when it stands alone and impersonation beside the real
    «राम»; three rounds of per-character rules each let such a pair through.
    The second of a pair is refused, whichever arrives second, before a
    one-use invite is spent; and it may not be renamed into either."""
    for first, second in ((real, twin), (twin, real)):
        store = session['store']
        store.add_invite(f'one-{len(store.participants())}-{first == real}', max_uses=2)
        code = f'one-{len(store.participants())}-{first == real}'
        joined = client.post('/ext/collab/v1/join', json={'protocol_major': 2, 'version': '2.0.0',
                                                           'invite': code, 'name': first})
        assert joined.status_code == 200, (first, joined.text)
        before = len(store.participants())
        again = client.post('/ext/collab/v1/join', json={'protocol_major': 2, 'version': '2.0.0',
                                                          'invite': code, 'name': second})
        assert again.status_code == 409 and 'reads the same' in again.text, (second, again.text)
        assert len(store.participants()) == before
        other = client.post('/ext/collab/v1/join', json={'protocol_major': 2, 'version': '2.0.0',
                                                          'invite': code, 'name': 'somebody else'})
        assert other.status_code == 200, 'the refusal spent the invite'
        token = other.json()['token']
        renamed = client.post('/ext/collab/v1/rename', json={'name': second},
                              headers={'Collab-Protocol-Major': '2', 'Collab-Version': '2.0.0',
                                       'Authorization': f'Bearer {token}'})
        assert renamed.status_code == 409, renamed.text
        for person in store.participants():
            if person.name in (first, 'somebody else'):
                store.revoke(person.id)


@pytest.mark.parametrize('name', ['👩‍💻 dev', 'Việt', 'שָׁלוֹם', 'می‌خواهم', 'tester ❤️', '⠓⠊',
                                  '👨‍👩‍👧 team', '👩🏽‍💻', '1️⃣ first', 'क्‍ष', 'علی‌رضا'])
def test_names_written_correctly_with_joiners_marks_and_emoji_still_join(client, session, name):
    """A style selector on an emoji, a joiner inside a word, a few combining
    marks and Braille are how these are written; none is refused."""
    response = client.post('/ext/collab/v1/join', json={'protocol_major': 2, 'version': '2.0.0',
        'invite': session['invite'], 'name': name})
    assert response.status_code == 200, response.text
    assert any(person.name == name for person in session['store'].participants())
