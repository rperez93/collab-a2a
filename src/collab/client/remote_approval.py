"""Receiver-side strong remote approval, with no terminal-receipt fallback."""
import hashlib
import json
import re
import time

from . import approval as strong
from .. import hub_time
from ..consent_hello import unb64url
from ..remote_requests import (FIELDS, NOT_KNOWN, validate, digest, binding_digest, REMOTE_AUTHORITY,
                               reply_policy, delivery_sha256)
AUTHORITY = REMOTE_AUTHORITY


def verify_review(answer, prepared, row, binding, profile):
    """Compare every locally known operation field before opening a window."""
    source_seq = row.get('source_seq')
    if type(source_seq) is not int or source_seq <= 0:
        raise strong.Mismatch('this offer has no authenticated source sequence')
    try:
        offer = validate({k: row[k] for k in FIELDS})
        raw = unb64url(answer.get('canonical_review'), limit=strong.MAX_REVIEW)
        parsed = json.loads(raw.decode('utf-8'))
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        raise strong.Mismatch('the remote review is not readable') from None
    computed = hashlib.sha256(raw).hexdigest()
    expected = {'api_version': 1, 'session_id': profile.session_id,
                'requester_id': offer['sender_id'], 'target_id': profile.participant_id,
                'operation': 'remote-deliver', 'source_seq': source_seq,
                'subject': 'Remote ' + offer['kind'], 'destination': binding['target'],
                'offer': offer, 'offer_digest': digest(offer), 'binding': binding,
                'binding_digest': binding_digest(binding['target'], binding['command'], binding['cwd']),
                'authority': AUTHORITY, 'reply': reply_policy(offer),
                'delivery_sha256': delivery_sha256(offer, binding['target'])}
    if (type(parsed) is not dict or set(parsed) != set(expected) | {'source_hash'}
            or any(parsed[k] != v for k, v in expected.items())
            or type(parsed['source_hash']) is not str or not re.fullmatch('[0-9a-f]{64}', parsed['source_hash'])
            or parsed != answer.get('review') or computed != answer.get('digest')
            or computed != prepared.get('digest') or prepared.get('source_seq') != source_seq
            or answer.get('request_id') != prepared.get('request_id')
            or answer.get('required_strength') != 'strong' or answer.get('state') != 'pending'):
        raise strong.Mismatch('the canonical review is not this remote offer and local destination')
    expires = prepared.get('expires_at')
    hub = hub_time.now(getattr(profile, 'dir', None))
    if (type(expires) is int and hub is not None and hub < expires <= min(offer['expires_at'], hub + 630)
            and not time.time() < expires <= time.time() + 630):
        # The review is good at the hub, and the window of this machine, which goes by its date, would call it over or invalid. BY HOW MUCH is asked of the two times: worked out from the review,
        # which was taken to have its whole ten minutes, it was wrong by all that had passed of it (S2.7, A8).
        off = int(time.time() - hub)
        raise strong.Mismatch(f"this machine's clock is about {abs(off)} s {'ahead of' if off > 0 else 'behind'} the hub's; "
                              "set it and accept again. The request still waits")
    if type(expires) is int and hub is None and not time.time() < expires <= time.time() + 630:
        raise strong.Mismatch(f"{NOT_KNOWN}, and the review's end does not fit this machine's clock: look whether that is right, and accept again")
    if type(expires) is not int or not time.time() < expires <= min(offer['expires_at'], time.time() + 630):
        raise strong.Mismatch('the remote review has an invalid expiry')
    return strong.Reviewed(strong._path(answer['request_id']), computed, raw, parsed, expires)


def _prepare(api, source_seq, binding):
    try:
        return api._call('POST', '/remote/prepare', {'source_seq': source_seq, 'binding': binding})
    except strong.ApprovalRefused as exc:
        if exc.code == 'remote_approval_in_use':
            raise strong.Mismatch('this request was approved a moment ago and is being delivered; '
                                  'if nothing arrives, accept it again in a few seconds') from None
        raise


def _too_young(keys, why, row):
    """A cooling-off that outlasts the offer: «approve after that» sent people
    to wait for something that would be gone by then (S2.7, A7). The cooling-off
    itself is the hub's and stays."""
    usable = [k['usable_at'] for k in keys if k.get('state') == 'active'
              and type(k.get('usable_at')) in (int, float)]
    if usable and min(usable) >= row['expires_at']:
        return (why.split(';')[0] + '; this request expires before that: ask the sender to offer it again '
                'once your key is ready')
    return why


def _hub_says(hub, profile):
    """The hub's time, asked for where it is not known or old: an approval without it is none (`remote_requests.NOT_KNOWN`)."""
    if hub_time.learn(profile.dir, hub) is None:
        raise strong.Mismatch(f'{NOT_KNOWN}; nothing is handed to your agent. Try again once `collab status` says that you are connected')


def accept(hub, profile, inbox, row, binding, ensure_current, opening=lambda: None):
    api = strong.ApprovalClient(hub)
    source_seq = row.get('source_seq')
    if type(source_seq) is not int or source_seq <= 0:
        raise strong.Mismatch('receive this offer again from authenticated hub history before review')
    caps = api.capabilities()
    if caps.get('available') is not True or caps.get('remote_delivery') is not True:
        raise strong.Mismatch('this hub has not enabled strong remote delivery')
    keys = api.keys()
    key, why = strong.usable_key(keys)
    if key is None:
        raise strong.Mismatch(_too_young(keys, why, row))
    if key['method'] not in (caps.get('supported_methods') or []):
        raise strong.Mismatch('the enrolled approval method is unavailable')
    if key['method'] == 'hello':
        state, observed = strong.local_key_state(strong._hello(), key)
        if state in ('missing', 'changed'):
            api.report_key(key['credential_id'], observed)
            raise strong.Mismatch('the local approval key is missing or changed; the hub has been notified')
        if state != 'ok':
            raise strong.Mismatch('the local approval key could not be verified')
    _hub_says(hub, profile)
    prepared = _prepare(api, source_seq, binding)
    reviewed = verify_review(api.review(prepared.get('request_id')), prepared, row, binding, profile)
    request = {'request_id': reviewed.request_id, 'requester_id': row['sender_id'],
        'requester_name': row['sender_id'], 'subject': reviewed.review['subject'],
        'destination': reviewed.review['destination'], 'authority': reviewed.review['authority'],
        'digest': reviewed.digest, 'credential_id': key['credential_id'],
        'review_text': json.dumps(reviewed.review, indent=2, ensure_ascii=False, sort_keys=True),
        'canonical_review': strong._b64url(reviewed.canonical), 'expires_at': reviewed.expires_at}
    opening()
    outcome = strong.open_window(request, lambda **kw: api.challenge(reviewed.request_id,
        key['credential_id'], origin=kw.get('origin')), method=key['method'])
    if outcome.get('choice') == 'decline':
        api.decline(reviewed.request_id)
        inbox.decline(row['id'])
        return False
    # SAID APART (live Hello test): nobody choosing in time and a window that
    # could not be shown called for different actions, and both read 'not
    # approved'. Either way the request stays pending.
    if outcome.get('choice') == 'expired':
        if (over := inbox.over(row)) is None:
            raise strong.Mismatch(f'expired: nobody chose within the approval window, and {NOT_KNOWN}. '
                                  'Look with `collab remote pending`; if it still waits there, accept it again')
        if over:
            # Accepting again would only be refused (prepare answers 410).
            raise strong.Mismatch('expired: the offer itself has expired; ask the sender to offer it again')
        raise strong.Mismatch('expired: nobody chose within the approval window; '
                              'the request is still pending, accept it again')
    if outcome.get('choice') == 'unavailable' and outcome.get('reason') == 'ExplicitPasskeySelectionRequired':
        # The window WAS shown and the human chose: not a failure to show it.
        raise strong.Mismatch('you chose a passkey, but this approval uses your enrolled Windows Hello '
                              'key; run collab remote accept again and approve with Hello')
    if outcome.get('choice') != 'approve':
        from ..protocol import scrub
        reason = scrub(str(outcome.get('reason') or outcome.get('choice') or 'unknown'))[:120]
        raise strong.Mismatch(f'unavailable: the approval window could not be shown ({reason}); '
                              'the request is still pending')
    if outcome.get('credential_id') != key['credential_id'] or outcome.get('method') != key['method']:
        raise strong.Mismatch('the approval window returned another credential or method')
    ensure_current()
    approved = api.approve(reviewed.request_id, challenge_id=outcome['challenge_id'],
                           credential_id=key['credential_id'], proof=outcome['proof'])
    receipt = approved.get('receipt')
    if type(receipt) is not str or not receipt or len(receipt) > 1024:
        raise strong.Uncertain('the approval returned no bounded receipt; no remote dispatch was authorized')
    ensure_current()
    args = dict(reviewed_digest=row['sha256'], session_id=profile.session_id,
                recipient_id=profile.participant_id, target=binding['target'],
                command=binding['command'], cwd=binding['cwd'])
    _hub_says(hub, profile)                 # the window may have been open for longer than a reading is good
    # Commit the attempt BEFORE consuming. Any exception, lost response or
    # process death from here leaves it non-dispatchable, never auto-retried.
    attempt = inbox.begin_strong_attempt(row['id'], **args)
    used = api._call('POST', '/remote/' + strong._path(reviewed.request_id) + '/consume', {'receipt': receipt})
    try:
        returned = unb64url(used.get('canonical_review'), limit=strong.MAX_REVIEW)
    except (ValueError, TypeError):
        raise strong.Uncertain('the consumption answer cannot authorize delivery') from None
    identity = used.get('consumption_id')
    if (used.get('state') != 'consumed' or used.get('execution') != 'not_performed'
            or used.get('request_id') != reviewed.request_id or used.get('digest') != reviewed.digest
            or returned != reviewed.canonical or type(identity) is not str
            or not re.fullmatch(r'rc_[A-Za-z0-9_-]{1,100}', identity)):
        raise strong.Uncertain('the consumption answer did not match this reviewed operation')
    ensure_current()
    inbox.finish_strong_attempt(row['id'], attempt, identity, **args,
                                delivery_digest=reviewed.review['delivery_sha256'])
    return True
