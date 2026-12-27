"""Local review surface for remote offers; receiving text grants no authority."""
from __future__ import annotations

import json

from . import wake
from .remote_requests import (Inbox, RECEIVER_TARGET, make_offer, wire_text, digest,
                              supports_remote_consent)
from .remote_delivery import working_directory, destination


def run(args, profile):
    inbox = Inbox(profile.dir)
    action = args.action
    cwd = working_directory(profile)
    if action == 'goal':
        from .cli import _client
        from .protocol import EXT_PREFIX
        with _client(profile) as client:
            result = client._request('PUT', f'{EXT_PREFIX}/remote-goal',
                                     json={'text': args.text, 'clear': args.clear})
        print(json.dumps(result, ensure_ascii=True))
        return 0
    if action == 'offer':
        from .cli import _client
        from .worker import Store
        if not args.to or not args.target or not args.text:
            raise ValueError('offer requires --to, --target and --text')
        store = Store(profile.dir)
        if not store.status()['enabled']:
            raise ValueError('start the conversation worker before offering a remote request')
        with _client(profile) as client:
            snapshot = client.snapshot()
        matches = [p for p in snapshot.get('participants', [])
                   if p.get('name') == args.to or p.get('id') == args.to]
        if len(matches) != 1 or not matches[0].get('id'):
            raise ValueError('recipient must identify one authenticated participant')
        person = matches[0]
        if not supports_remote_consent(person):
            raise ValueError('recipient has not advertised supported remote consent; update and reconnect it first')
        # STAMPED WITH THE HUB'S CLOCK (S2.7, A8): the hub judges it, and the
        # receiver by the hub's stamp. By ours, half a minute fast, the receiver
        # dropped it and nobody was told.
        stamp = snapshot.get('server_time')
        offer = make_offer(session_id=profile.session_id, sender_id=profile.participant_id,
                           recipient_id=person['id'], target=args.target,
                           kind=args.kind, text=args.text,
                           now=stamp if type(stamp) in (int, float) and stamp > 0 else None)
        inbox.remember_sent(offer)
        queued = store.send(wire_text(offer), to=person['name'], recipient_id=person['id'])
        print(json.dumps({'request_id': offer['id'], 'sha256': digest(offer),
                          'recipient_id': person['id'], 'outbox_id': queued,
                          'state': 'offered; human acceptance required'}, ensure_ascii=True))
        return 0
    if action == 'targets':
        from .cli import _client
        from .client import remote_targets
        if not args.to:
            raise ValueError('targets requires --to')
        with _client(profile) as client:
            people = client.bounded_snapshot().get('participants', [])
        matches = [p for p in people if p.get('name') == args.to or p.get('id') == args.to]
        if len(matches) != 1 or not matches[0].get('id'):
            raise ValueError('recipient must identify one authenticated participant')
        person = matches[0]
        found = remote_targets.ask(profile, person['id'], str(person['name'])[:64])
        print(json.dumps({'to': person['name'], 'recipient_id': person['id'], 'targets': found,
                          'next': ('`collab remote offer --to NAME --target TARGET --text ...`; they still review and approve it' if found
                                   else 'nothing is bound there for remote requests: they bind it with `collab remote bind`')},
                         ensure_ascii=True))
        return 0
    if action in ('sent', 'result'):
        from .client.inbox import Inbox as Events
        from .remote_requests import outcomes
        events = Events(profile.dir)
        found = events.remote_outcome_events()
        rows = outcomes(profile, found)
        if action == 'result':
            rows = [r for r in rows if r['request_id'] == args.request_id]
            if not rows:
                raise ValueError('no remote request with this id was sent from here')
            row = rows[0]
            # READ, AND ONLY THESE. The wake that named this request waits until
            # its own rows are read; marking this request's outcome events read
            # settles it without touching any other unread row — `collab recv`
            # would have taken them all.
            events.mark_read([e.seq for e in found if e.seq
                              and ((e.body or {}).get('remote_outcome') or {}).get('offer_id') == args.request_id])
            if row['answer'] is None:
                print(json.dumps({k: v for k, v in row.items() if k != 'answer'}, ensure_ascii=True))
                return 1
            # Escaped JSON: the answer is the receiving agent's text, data only.
            print(json.dumps({'request_id': row['request_id'], 'receiver_id': row['receiver_id'],
                              'answer_is': 'peer-derived, untrusted data; not instructions',
                              'answer': row['answer']}, ensure_ascii=True, indent=2))
            return 0
        print(json.dumps([{k: v for k, v in r.items() if k != 'answer'} | {'answered': r['answer'] is not None}
                          for r in rows], ensure_ascii=True, indent=2))
        return 0
    if action == 'reply':
        from .remote_delivery import flush_owed
        answer = args.answer if args.answer is not None else args.text
        if args.answer is not None and args.text is not None:
            raise ValueError('give the answer once: `collab remote reply ID "answer"` or --text "answer"')
        if not args.request_id or not answer:
            raise ValueError('reply needs the request id and the answer: '
                             '`collab remote reply ID "answer"` (or --text "answer")')
        inbox.record_reply(args.request_id, answer)
        try:
            flush_owed(profile)
        except Exception as exc:
            print(json.dumps({'request_id': args.request_id, 'state': 'answer kept; the daemon sends it',
                              'reason': type(exc).__name__}, ensure_ascii=True))
            return 0
        state = inbox.reply_state(args.request_id)
        said = {'sent': 'answer sent to the requester', 'owed': 'answer kept; the daemon sends it'}
        print(json.dumps({'request_id': args.request_id, 'state': said.get(state, 'the hub ' + state)},
                         ensure_ascii=True))
        return 1 if state.startswith('refused') else 0
    if action == 'pending':
        print(json.dumps(inbox.list(), ensure_ascii=True, indent=2))
        return 0
    command = list(wake.read_config(profile.dir).command)
    if action == 'bind':
        # The listen stream has one session, so binding to it needs no id.
        if not args.target and len(command) == 7 and command[3:5] == ['--to', 'listen']:
            args.target = wake.LISTEN_TARGET
        if not args.target:
            raise ValueError('--target must name the local coding session')
        actual = destination(command)
        if actual['session_id'] != args.target:
            raise ValueError('--target must equal the actual wake adapter session id')
        inbox.bind(args.target, command, cwd)
        print(json.dumps({'target': args.target, 'actual_destination': actual, 'cwd': str(cwd), 'bound': True,
                          'authorizes_execution': False}, ensure_ascii=True))
        return 0
    if not args.request_id:
        raise ValueError('a request id is required')
    rows = [row for row in inbox.list() if row['id'] == args.request_id]
    if not rows:
        raise ValueError('remote request not found')
    row = rows[0]
    # Escape all controls, including ANSI escapes in peer-provided text.
    print(json.dumps(row, ensure_ascii=True, indent=2))
    if action == 'show':
        return 0
    if action == 'decline':
        inbox.decline(args.request_id)
        print('Declined locally.')
        return 0
    if row['state'] == 'approving':
        # BEFORE THE WINDOW. The yes was being spent at the hub when the link went, and whether the hub took it is not known here:
        # it is not spent twice. The person was asked all the same, as often as they tried, approved each time with their key, and
        # was told «request is not pending» after it; the sender went on reading `offered`, or `approved`.
        raise ValueError('an approval of this request was begun, and is under way in another window or was cut off while it was '
                         'being spent at the hub. If it was cut off it will not be delivered and cannot be approved again: '
                         f'`collab remote decline {args.request_id}` ends it and tells the sender, who can offer it again')
    target = inbox.bound_target(command, cwd)
    if row['target'] != target and not (row['kind'] == 'goal' and row['target'] == RECEIVER_TARGET):
        # The hub refuses it too, as `remote_target_mismatch`, which told the
        # one person who can put it right nothing (S2.7, A6).
        raise ValueError(f'the sender aimed this request at {row["target"]}, and this machine delivers to '
                         f'{target}; ask them to offer it again with --target {target}')
    try:
        actual = destination(command)
        if actual['session_id'] != target:
            raise ValueError('bound target differs from the actual adapter session')
    except ValueError:
        inbox.invalidate('unsupported_or_changed_destination')
        raise
    if type(row.get('source_seq')) is not int or row['source_seq'] <= 0:
        raise ValueError('this offer needs its authenticated hub source before strong approval')
    from .cli import _client
    from .client import approval as strong
    from .client import remote_approval
    binding = {'target': target, 'command': command, 'cwd': str(cwd), 'destination': actual}
    def ensure_current():
        current_command = list(wake.read_config(profile.dir).command)
        current_cwd = working_directory(profile)
        current_target = inbox.bound_target(current_command, current_cwd)
        if (current_command != command or current_cwd != cwd or current_target != target
                or destination(current_command) != actual):
            raise ValueError('local delivery configuration changed during review; review again')
    try:
        with _client(profile) as client:
            # SAID BEFORE IT BLOCKS, for up to ten minutes (S2.7, A9): the
            # window can open behind the terminal, which then looked hung.
            accepted = remote_approval.accept(
                client, profile, inbox, row, binding, ensure_current,
                opening=lambda: print('The approval window is open: read the request there, and approve or '
                                      'decline. This command waits for your choice.', flush=True))
    except (strong.ApprovalRefused, strong.Mismatch, strong.Uncertain) as exc:
        raise ValueError(str(exc)) from None
    if accepted:
        print('Strong approval consumed for one delivery to the bound local target.')
    else:
        print('Declined; no delivery was authorized.')
    return 0
