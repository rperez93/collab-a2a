"""Receiver-local, single-use consent for untrusted remote prompt/goal offers.

Transport receipt is not consent. Only the local accept path may authorize a
reviewed digest for an explicitly selected local delivery binding. A dispatch
with an uncertain outcome is never automatically replayed.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
import uuid

from . import instant
from .private_dirs import private_db, private_folder

logger = logging.getLogger(__name__)

MAX_TEXT_BYTES = 6000
MAX_RECORDS = 128
MAX_SENDER_RECORDS = 16
MAX_TTL = 3600
RECEIVER_TARGET = "receiver-selected"
REMOTE_AUTHORITY = ("Uses the existing coding session permissions; may modify files and run commands. "
                    "No additional sandbox is applied.")


#: The longest answer a receiving agent may send back, in UTF-8 bytes.
REPLY_MAX_BYTES = 16384
#: How long after consumption a reply is accepted and its correlation kept.
REPLY_WINDOW = 6 * 3600
#: Longer than any adapter timeout (300 s): a launch still open this long died.
STALE_LAUNCH = 900
OUTCOME_STATES = ('approved', 'delivered', 'failed', 'uncertain', 'answered', 'declined')


def reply_footer(offer):
    """Written by collab, never by the requester, and shown in the review."""
    return ('When you are done, send your answer back with:\n'
            f'  collab remote reply {offer["id"]} "<your answer>"\n'
            f'It goes automatically to participant {offer["sender_id"]}, who sent this request, '
            f'at most {REPLY_MAX_BYTES} UTF-8 bytes. Send one answer; leave out anything '
            'they should not see, such as secrets, local paths or command lines.')


def reply_policy(offer):
    """The return path the human approves along with the delivery."""
    return {'recipient_id': offer['sender_id'], 'max_bytes': REPLY_MAX_BYTES,
            'window_seconds': REPLY_WINDOW, 'footer': reply_footer(offer)}


def delivery_text(offer, target):
    """The exact bytes the receiving agent is given. The review binds their
    SHA-256, so nothing is appended after the human approved."""
    return ('Human-approved remote ' + offer['kind'] + ' request.\n'
            'Request: ' + offer['id'] + '\n'
            'Target: ' + target + '\n\n' + offer['text'] + '\n\n' + reply_footer(offer))


def delivery_sha256(offer, target):
    return hashlib.sha256(delivery_text(offer, target).encode('utf-8')).hexdigest()


def check_answer(answer):
    if not isinstance(answer, str) or not answer.strip() or '\0' in answer:
        raise ValueError('an answer is nonempty text without NUL')
    try:
        size = len(answer.encode('utf-8'))
    except UnicodeError as exc:
        raise ValueError('an answer must be UTF-8') from exc
    if size > REPLY_MAX_BYTES:
        raise ValueError(f'an answer is at most {REPLY_MAX_BYTES} UTF-8 bytes')
    return answer


class RemoteQueueFull(ValueError):
    """A bounded receiver queue refused further offers without evicting any."""
FIELDS = frozenset({'id', 'session_id', 'sender_id', 'recipient_id', 'target',
                    'kind', 'text', 'created_at', 'expires_at'})
TERMINAL = ('declined', 'expired', 'delivered', 'failed', 'uncertain')


#: Names in one answer to «which targets may I name» (`server/remote_targets.py`). A participant has one bound target today.
MAX_TARGET_NAMES = 8


def target_names(value):
    """`value`, if it is a list of names that a request can be aimed at, and None for anything else."""
    try:
        return [_identifier(one, 'target') for one in value] if isinstance(value, list) and len(value) <= MAX_TARGET_NAMES else None
    except ValueError:
        return None


def _identifier(value, name):
    pattern = r'[A-Za-z0-9_.:%-]{1,200}' if name in ('target', 'local target') else r'[A-Za-z0-9_.:-]{1,200}'
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f'invalid {name}')
    return value


def validate(value):
    if not isinstance(value, dict) or set(value) != FIELDS:
        raise ValueError('unexpected or missing remote offer fields')
    result = {name: _identifier(value[name], name) for name in
              ('id', 'session_id', 'sender_id', 'recipient_id', 'target')}
    if not re.fullmatch(r'rq_[a-f0-9]{32}', result['id']):
        raise ValueError('invalid remote request id')
    if value['kind'] not in ('prompt', 'goal'):
        raise ValueError('offer kind must be prompt or goal')
    text = value['text']
    if not isinstance(text, str) or not text.strip() or '\0' in text:
        raise ValueError('offer text must be nonempty text without NUL')
    try:
        size = len(text.encode('utf-8'))
    except UnicodeError as exc:
        raise ValueError('offer text must be UTF-8') from exc
    if size > MAX_TEXT_BYTES:
        raise ValueError('offer text exceeds 6000 UTF-8 bytes')
    for name in ('created_at', 'expires_at'):
        number = value[name]
        try:
            valid = type(number) in (int, float) and number >= 0 and math.isfinite(number)
        except OverflowError:
            valid = False
        if not valid:
            raise ValueError(f'invalid {name}')
        result[name] = float(number)
    if not 0 < result['expires_at'] - result['created_at'] <= MAX_TTL:
        raise ValueError('offer lifetime must be at most one hour')
    return {**result, 'kind': value['kind'], 'text': text}


def digest(offer):
    data = json.dumps(validate(offer), sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')
    return hashlib.sha256(data).hexdigest()


def make_offer(*, session_id, sender_id, recipient_id, target, kind, text,
               now=None, ttl=900):
    now = time.time() if now is None else now
    return validate(dict(id='rq_' + uuid.uuid4().hex, session_id=session_id,
                         sender_id=sender_id, recipient_id=recipient_id,
                         target=target, kind=kind, text=text,
                         created_at=now, expires_at=now + ttl))


def binding_digest(target, command, cwd=None):
    """Bind approval to a locally reviewed target AND exact local argv."""
    _identifier(target, 'local target')
    if (not isinstance(command, list) or not command or len(command) > 100
            or any(not isinstance(arg, str) or not arg or '\0' in arg for arg in command)):
        raise ValueError('a configured local delivery command is required')
    raw = json.dumps([target, command, str(Path(cwd or Path.cwd()).resolve())], ensure_ascii=False).encode('utf-8')
    if len(raw) > 32768:
        raise ValueError('local delivery command is too large')
    return hashlib.sha256(raw).hexdigest()


NOT_KNOWN = "the hub's time is not known here yet, so nobody can tell whether this request is over"


class OfferOver(ValueError):
    """It had ended when it was heard. `ended` and `hub` are the hub's times."""

    def __init__(self, ended, hub):
        super().__init__('offer is expired')
        self.ended, self.hub = ended, hub

    def said(self):
        """With both times and this machine's own: nobody could see from «refused» that a clock was at fault."""
        def at(moment):
            try:
                return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(moment))
            except (OverflowError, OSError, ValueError):
                return 'a time that cannot be read'
        return (f"a remote request was over before it was heard here: it ended at {at(self.ended)} and it is {at(self.hub)} now, both by the hub's clock; "
                f"by this machine's it is {at(time.time())}")


def _ahead(mine, hub):
    """By how much this machine's clock is ahead of the hub's, for an end that is shown here; 0 where the hub's is not known.
    TO THE HALF MINUTE: worked out anew each time to the microsecond, the same request was another one at every look, and its panel was drawn again."""
    return 30 * round((mine - hub) / 30) if hub is not None else 0


#: How long a look at the store waits for whoever writes, and how many requests it names.
LOOK_SECONDS, LOOK_NAMES = 1.0, 4


def waiting_here(directory, *, now=None):
    """What `Inbox.waiting` says, for `collab status` and `collab check`, and NOTHING IS WRITTEN for it: `{'waiting': [...], 'more': n}`, `{}` where nothing waits.

    Opening the inbox takes its write lock, lets what is over expire and writes that into the audit: right for whoever asks for the requests,
    and not for a command that an agent runs on a loop. So what is over still stands here as `pending`, and its end is judged at this look.

    WHERE THE HUB'S TIME IS NOT KNOWN (`hub_time`) no end can be judged, and a request is kept and shown. But a listener that was stopped yesterday has yesterday's in its
    store: once its whole life has passed here since it came in, it is over. This machine's clock says no more than that, and nothing is approved by it.
    `error`: the store cannot be read, which is not «nothing waits»: another holds it, or one that wrote was killed and left it half done."""
    from . import hub_time
    from .atomic import to_read
    path = Path(directory) / 'remote-requests' / 'inbox.sqlite'
    try:
        if not path.exists():
            return {}
        with closing(sqlite3.connect(to_read(path), uri=True, timeout=LOOK_SECONDS)) as db:
            db.text_factory = bytes                     # or one row that is no UTF-8 hid all the others
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='offers'").fetchone():
                return {}                               # the file is there a moment before its tables
            rows = db.execute("SELECT payload,updated FROM offers WHERE state='pending'").fetchall()
    except (OSError, sqlite3.Error) as exc:
        return {'waiting': [], 'more': 0, 'error': f'the remote requests cannot be read ({type(exc).__name__})'}
    hub, mine = hub_time.now(directory) if now is None else now, time.time() if now is None else now
    found = []
    for payload, came in rows:
        try:
            offer = validate(json.loads(payload))
            if offer['expires_at'] <= hub if hub is not None else not 0 <= mine - came < offer['expires_at'] - offer['created_at']:
                continue
        except (ValueError, TypeError, RecursionError):
            continue                                    # no request of ours: it does not hide the others
        found.append(offer)
    found.sort(key=lambda offer: offer['expires_at'])
    waiting = [{'id': offer['id'], 'sender_id': offer['sender_id'], 'kind': offer['kind'],
                'expires_at': None if hub is None else offer['expires_at'] + _ahead(mine, hub)} for offer in found]
    return {'waiting': waiting[:LOOK_NAMES], 'more': max(len(waiting) - LOOK_NAMES, 0)} if waiting else {}


class Inbox:
    """Private bounded queue. Call synchronous IO off the daemon event loop.

    The hub and peers cannot write this database. Approval is not accepted in
    an offer, a chat response, or any remote status update. Local programs run
    with the user's privileges, as with existing wake configuration.
    """
    def __init__(self, root):
        self.root = Path(root) / 'remote-requests'
        self.path = self.root / 'inbox.sqlite'

    def _hub_now(self, now=None):
        """The time by which the END of an offer is judged: the hub's, whose times it carries (`hub_time`), never this machine's. None where the hub's is not
        known: a request is KEPT AND SHOWN then, and none is approved, claimed or run (`NOT_KNOWN`). `now`: a caller's that knows it."""
        if now is not None:
            return now
        from . import hub_time
        return hub_time.now(self.root.parent)

    def over(self, offer, *, now=None):
        """Has it ended, by the hub's time? None where that is not known."""
        hub = self._hub_now(now)
        return None if hub is None else offer['expires_at'] <= hub

    def _audit(self, event, offer, *, binding='', details=None):
        from . import consent
        consent.audit(self.root.parent, event=event, subject='remote',
                      request_id=offer['id'], digest=digest(offer), binding=binding,
                      details={'session_id': offer['session_id'],
                               'sender_id': offer['sender_id'],
                               'recipient_id': offer['recipient_id'], **(details or {})})

    def _revoke(self, db, rows, *, now, reason, state='failed'):
        rows = list(rows)
        for row in rows:
            db.execute('UPDATE offers SET state=?,updated=? WHERE id=?', (state, now, row['id']))
            # (delivery_started defaults to 1 on an unclaimed row; only a
            # dispatching row's flag says whether the adapter was started.)
            # An `approving` row may have been consumed by the hub before the
            # local step failed; if the hub never consumed it, it answers the
            # report with unknown_remote_approval and the row is dropped.
            if row['state'] == 'approving' or (row['consumption_id'] is not None and (
                    row['state'] == 'accepted' or (row['state'] == 'dispatching' and not row['delivery_started']))):
                # The hub consumed the approval but nothing reached the agent.
                self._outcome(db, row['id'], 'failed', now)
        try:
            for row in rows:
                self._audit('revocation_requested', json.loads(row['payload']),
                            binding=row['binding'] or '', details={'reason': reason})
        except BaseException:
            # Losing audit storage must never resurrect a revoked approval.
            db.commit()
            raise

    @contextmanager
    def _db(self):
        private_folder(self.root)
        os.chmod(self.root, 0o700)
        db = sqlite3.connect(private_db(self.path), timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute('CREATE TABLE IF NOT EXISTS offers '
                       '(id TEXT PRIMARY KEY, digest TEXT NOT NULL, payload TEXT NOT NULL, '
                       'state TEXT NOT NULL, binding TEXT, receipt TEXT, updated REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS local_binding '
                       '(singleton INTEGER PRIMARY KEY CHECK(singleton=1), '
                       'target TEXT NOT NULL, digest TEXT NOT NULL)')
            db.execute('BEGIN IMMEDIATE')
            columns = {row[1] for row in db.execute('PRAGMA table_info(offers)')}
            if 'approval_version' not in columns:
                db.execute('ALTER TABLE offers ADD COLUMN approval_version INTEGER NOT NULL DEFAULT 0')
            for name, kind in (('source_seq', 'INTEGER'), ('consumption_id', 'TEXT')):
                if name not in columns:
                    db.execute(f'ALTER TABLE offers ADD COLUMN {name} {kind}')
            if 'delivery_started' not in columns:
                # Existing in-flight rows may already have reached an adapter.
                db.execute('ALTER TABLE offers ADD COLUMN delivery_started INTEGER NOT NULL DEFAULT 1')
            if 'delivery_sha256' not in columns:
                db.execute('ALTER TABLE offers ADD COLUMN delivery_sha256 TEXT')
            # OUTBOXES, written in the same transaction as the state they
            # report: a report is owed from the commit on, and `flush` sends
            # it until the hub has it. A flag set before a POST is not delivery.
            db.execute('CREATE TABLE IF NOT EXISTS outcomes (id TEXT PRIMARY KEY, state TEXT NOT NULL, '
                       'key TEXT NOT NULL, sent INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS replies (id TEXT PRIMARY KEY, key TEXT NOT NULL, '
                       'answer TEXT NOT NULL, sha256 TEXT NOT NULL, sent INTEGER NOT NULL DEFAULT 0, '
                       'updated REAL NOT NULL)')
            # What THIS participant offered: an outcome is shown only for an
            # offer recorded here, to the recipient and content recorded here.
            for table in ('outcomes', 'replies'):
                if 'refused' not in {r[1] for r in db.execute(f'PRAGMA table_info({table})')}:
                    db.execute(f'ALTER TABLE {table} ADD COLUMN refused TEXT')
            if 'kept_at' not in {r[1] for r in db.execute('PRAGMA table_info(replies)')}:
                # How long an answer waited here for the host (`collab.held`). collab 2.5 names the columns it writes and reads.
                db.execute("ALTER TABLE replies ADD COLUMN kept_at TEXT NOT NULL DEFAULT ''")
            db.execute('CREATE TABLE IF NOT EXISTS sent (id TEXT PRIMARY KEY, recipient_id TEXT NOT NULL, '
                       'digest TEXT NOT NULL, created REAL NOT NULL)')
            if 'expires' not in {r[1] for r in db.execute('PRAGMA table_info(sent)')}:
                db.execute('ALTER TABLE sent ADD COLUMN expires REAL')
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS offers_consumption ON offers(consumption_id) WHERE consumption_id IS NOT NULL')
            # Earlier local terminal grants are not strong hub approval.
            self._revoke(db, db.execute("SELECT * FROM offers WHERE state='accepted' AND approval_version<3"),
                         now=time.time(), reason='legacy_approval')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _outcome(db, request_id, state, now):
        """Owe the hub one delivery report; the first state recorded stands."""
        db.execute('INSERT OR IGNORE INTO outcomes(id,state,key,sent,updated) VALUES (?,?,?,0,?)',
                   (request_id, state, secrets.token_urlsafe(24), now))

    def _expire(self, db, now, hub):
        """`hub`: `_hub_now`. `now` is this machine's, for what it wrote down itself."""
        for row in list(db.execute('SELECT * FROM offers')):
            expires = json.loads(row['payload'])['expires_at']
            # Keep expired tombstones for one maximum offer lifetime. Receipt
            # independently rejects expired offers, so compaction cannot turn
            # the original content into a valid fresh approval. Never discard
            # an ambiguous in-flight dispatch as a side effect of intake.
            if row['state'] in ('pending', 'accepted', 'approving') and hub is not None and expires <= hub:
                self._revoke(db, [row], now=now, reason='expired', state='expired')
            # A launch whose process died never finished: past any adapter
            # timeout it is uncertain, reported once, and never relaunched.
            if (row['state'] == 'dispatching' and row['delivery_started']
                    and row['consumption_id'] is not None and row['updated'] + STALE_LAUNCH <= now):
                db.execute("UPDATE offers SET state='uncertain',updated=? WHERE id=?", (now, row['id']))
                self._outcome(db, row['id'], 'uncertain', now)
            # A consumed request stays for the reply window, so its agent can
            # still answer; anything else goes after one offer lifetime.
            keep = REPLY_WINDOW if row['consumption_id'] is not None else MAX_TTL
            # An unsent report or reply goes with it: past this window the hub
            # refuses it anyway (remote_reply_window_closed).
            if row['state'] != 'dispatching' and hub is not None and expires + keep <= hub:
                db.execute('DELETE FROM offers WHERE id=?', (row['id'],))
                db.execute('DELETE FROM outcomes WHERE id=?', (row['id'],))
                db.execute('DELETE FROM replies WHERE id=?', (row['id'],))

    def receive(self, value, *, session_id, sender_id, recipient_id, now=None, source_seq=None,
                arrived=None):
        """IDs must come from authenticated transport, never the offer body.

        `arrived` is when the HUB took the message. Whether an offer is from
        the future is judged by that clock where it is known: judged by this
        machine's alone, an offer was dropped for good because the two people's
        clocks disagreed by half a minute (S2.7, A8)."""
        offer = validate(value)
        if (offer['session_id'], offer['sender_id'], offer['recipient_id']) != (session_id, sender_id, recipient_id):
            raise ValueError('offer does not match authenticated routing')
        if source_seq is not None and (type(source_seq) is not int or not 0 < source_seq <= 2**63 - 1):
            raise ValueError('invalid authenticated source sequence')
        fingerprint = digest(offer)
        with self._db() as db:
            hub = self._hub_now(now)
            now = time.time() if now is None else now
            if offer['created_at'] > max(now, arrived or 0, hub or 0) + 30:
                self._audit('offer_refused', offer, details={'reason': 'from_the_future'})
                raise ValueError("offer is from the future: the sender's clock is ahead of the hub's")
            if hub is not None and offer['expires_at'] <= hub:
                self._audit('offer_refused', offer, details={'reason': 'expired'})
                raise OfferOver(offer['expires_at'], hub)
            self._expire(db, now, hub)
            old = db.execute('SELECT digest,source_seq FROM offers WHERE id=?', (offer['id'],)).fetchone()
            if old:
                if old['digest'] != fingerprint:
                    raise ValueError('request id reused with different content')
                if source_seq is not None:
                    if old['source_seq'] is not None and old['source_seq'] != source_seq:
                        raise ValueError('request id reused with different source sequence')
                    if old['source_seq'] is None:
                        db.execute('UPDATE offers SET source_seq=? WHERE id=?', (source_seq, offer['id']))
                return False
            # Requests a human approved and the hub consumed do not count: they
            # stay only for the reply window and cannot be added by a peer.
            if not self._room(db, MAX_RECORDS, hub):
                self._audit('offer_refused', offer, details={'reason': 'queue_full'})
                raise RemoteQueueFull('remote request queue is full; wait for expired records to be compacted')
            if not self._room(db, MAX_SENDER_RECORDS, hub, sender_id):
                self._audit('offer_refused', offer, details={'reason': 'sender_queue_full'})
                raise RemoteQueueFull('remote sender queue limit reached; wait for expiry and compaction')
            self._audit('offer_received', offer)
            db.execute('INSERT INTO offers(id,digest,payload,state,binding,receipt,updated,source_seq) VALUES (?,?,?,?,NULL,NULL,?,?)',
                       (offer['id'], fingerprint, json.dumps(offer), 'pending', now, source_seq))
        return True

    def _room(self, db, most, hub, sender=None):
        """Is there room for one more, of `sender` or in all? WHAT IS OVER GIVES WAY FIRST, the oldest of it: it stood for an hour so that it could not be put in again, and its end, by the hub's time,
        keeps it out as well. And WHERE THE HUB'S TIME IS NOT KNOWN the oldest that waits does, or requests that were over long ago filled the queue and a good one was refused: nobody can tell them
        apart then. In all, one of whoever has the most, so that nobody can put out another's. By the hub's order (`source_seq`) and by no clock."""
        rows = [(row, json.loads(row['payload'])['sender_id']) for row in db.execute('SELECT * FROM offers WHERE consumption_id IS NULL ORDER BY source_seq IS NOT NULL, source_seq, rowid')]
        if sender is not None:
            rows = [(row, of) for row, of in rows if of == sender]
        while len(rows) >= most:
            gone = next((one for one in rows if one[0]['state'] == 'expired'), None)
            if gone is None and hub is None:
                held = {}
                for _, of in rows:
                    held[of] = held.get(of, 0) + 1
                gone = next((one for one in rows if one[0]['state'] == 'pending' and held[one[1]] == max(held.values())), None)
                if gone is not None:
                    self._audit('offer_refused', json.loads(gone[0]['payload']), details={'reason': 'gave_way'})
                    logger.warning("a remote request that waited gave way to a newer one: %s are kept, and %s", len(rows), NOT_KNOWN)
            if gone is None:
                return False
            db.execute('DELETE FROM offers WHERE id=?', (gone[0]['id'],))
            db.execute('DELETE FROM outcomes WHERE id=? AND sent=1', (gone[0]['id'],))        # one that is owed is still sent
            rows.remove(gone)
        return True

    def list(self, *, now=None):
        hub, now = self._hub_now(now), time.time() if now is None else now
        with self._db() as db:
            self._expire(db, now, hub)
            return [{**json.loads(row['payload']), 'sha256': row['digest'],
                     'state': row['state'], 'source_seq': row['source_seq']} for row in db.execute('SELECT * FROM offers ORDER BY updated,id')]

    def bind(self, target, command, cwd=None):
        """Select a local target without authorizing any remote content.

        Store only its fingerprint: dispatch must obtain argv from the local
        wake configuration, never from a peer or this request database.
        Changing the binding invalidates outstanding approvals permanently.
        """
        fingerprint = binding_digest(target, command, cwd)
        with self._db() as db:
            old = db.execute('SELECT target,digest FROM local_binding WHERE singleton=1').fetchone()
            if old and (old['target'], old['digest']) == (target, fingerprint):
                return
            self._revoke(db, db.execute("SELECT * FROM offers WHERE (state IN ('accepted','approving') OR (state='dispatching' AND delivery_started=0))"),
                         now=time.time(), reason='local_binding_changed')
            db.execute('INSERT OR REPLACE INTO local_binding VALUES (1,?,?)',
                       (target, fingerprint))

    def invalidate(self, reason):
        with self._db() as db:
            self._revoke(db, db.execute("SELECT * FROM offers WHERE (state IN ('accepted','approving') OR (state='dispatching' AND delivery_started=0))"),
                         now=time.time(), reason=reason)

    def bound_target(self, command, cwd=None):
        """Return the receiver-selected target only while local argv matches."""
        with self._db() as db:
            row = db.execute('SELECT target,digest FROM local_binding WHERE singleton=1').fetchone()
            if not row:
                raise ValueError('no local remote-delivery target is bound')
            try:
                matches = binding_digest(row['target'], command, cwd) == row['digest']
            except ValueError:
                matches = False
            if matches:
                return row['target']
            self._revoke(db, db.execute("SELECT * FROM offers WHERE (state IN ('accepted','approving') OR (state='dispatching' AND delivery_started=0))"),
                         now=time.time(), reason='local_binding_changed')
        raise ValueError('local delivery command changed; bind and review again')

    def accept(self, request_id, *, reviewed_digest, session_id, recipient_id,
               target, command, approval, now=None, cwd=None):
        """Legacy terminal receipts cannot authorize remote execution."""
        raise ValueError('strong hub approval is required; terminal receipts are not accepted')

    def _strong_review(self, db, row, *, reviewed_digest, session_id, recipient_id,
                       target, command, cwd, hub):
        binding = binding_digest(target, command, cwd)
        selected = db.execute('SELECT target,digest FROM local_binding WHERE singleton=1').fetchone()
        if not selected or (selected['target'], selected['digest']) != (target, binding):
            raise ValueError('local destination is not bound to this command')
        offer = validate(json.loads(row['payload']))
        goal_choice = offer['kind'] == 'goal' and offer['target'] == RECEIVER_TARGET
        if ((offer['session_id'], offer['recipient_id']) != (session_id, recipient_id)
                or (offer['target'] != target and not goal_choice)):
            raise ValueError('local destination does not match the reviewed offer')
        if reviewed_digest != row['digest'] or digest(offer) != row['digest']:
            raise ValueError('reviewed content changed')
        if hub is None:
            raise ValueError(NOT_KNOWN)
        if offer['expires_at'] <= hub:
            raise ValueError('offer is expired')
        if type(row['source_seq']) is not int or row['source_seq'] <= 0:
            raise ValueError('offer has no authenticated source sequence')
        return offer, binding

    def begin_strong_attempt(self, request_id, *, reviewed_digest, session_id,
                             recipient_id, target, command, cwd=None, now=None):
        """Persist an irreversible local attempt BEFORE consuming hub approval.

        An interrupted or uncertain attempt is never returned to pending and
        cannot be claimed. Only this attempt's caller may finish it after a
        verified hub consumption response; there is no automatic retry path.
        """
        with self._db() as db:
            hub, moment = self._hub_now(now), time.time() if now is None else now
            self._expire(db, moment, hub)
            row = db.execute('SELECT * FROM offers WHERE id=?', (request_id,)).fetchone()
            if not row or row['state'] != 'pending':
                raise ValueError('request is not pending')
            offer, binding = self._strong_review(db, row, reviewed_digest=reviewed_digest,
                session_id=session_id, recipient_id=recipient_id, target=target,
                command=command, cwd=cwd, hub=hub)
            attempt = secrets.token_urlsafe(32)
            self._audit('strong_attempt_requested', offer, binding=binding)
            db.execute("UPDATE offers SET state='approving',receipt=?,binding=?,updated=? WHERE id=?",
                       (attempt, binding, moment, request_id))
        return attempt

    def finish_strong_attempt(self, request_id, attempt, consumption_id, *, reviewed_digest,
                              session_id, recipient_id, target, command, cwd=None, now=None,
                              delivery_digest=None):
        """Record a verified strong hub consumption; never substitute a local receipt."""
        failure = None
        with self._db() as db:
            hub, moment = self._hub_now(now), time.time() if now is None else now
            row = db.execute("SELECT * FROM offers WHERE id=? AND state='approving'", (request_id,)).fetchone()
            if (not row or type(attempt) is not str or len(attempt) > 128
                    or re.fullmatch(r'[A-Za-z0-9_-]{43}', attempt) is None
                    or not secrets.compare_digest(row['receipt'] or '', attempt)):
                raise ValueError('no matching strong approval attempt')
            try:
                _identifier(consumption_id, 'consumption id')
                offer, binding = self._strong_review(db, row, reviewed_digest=reviewed_digest,
                    session_id=session_id, recipient_id=recipient_id, target=target,
                    command=command, cwd=cwd, hub=hub)
                if row['binding'] != binding:
                    raise ValueError('local delivery binding changed during approval')
                if db.execute('SELECT 1 FROM offers WHERE consumption_id=?', (consumption_id,)).fetchone():
                    raise ValueError('hub consumption was already recorded')
                if delivery_digest != delivery_sha256(offer, target):
                    raise ValueError('the reviewed delivery text is not what would be delivered')
            except ValueError as exc:
                failure = exc
                self._revoke(db, [row], now=moment, reason='strong_approval_binding_changed')
            else:
                self._audit('acceptance_requested', offer, binding=binding,
                            details={'approval_version': 3})
                db.execute("UPDATE offers SET state='accepted',approval_version=3,consumption_id=?,"
                           "delivery_sha256=?,updated=? WHERE id=?",
                           (consumption_id, delivery_digest, moment, request_id))
        if failure is not None:
            raise failure

    def decline(self, request_id, *, now=None):
        now = time.time() if now is None else now
        with self._db() as db:
            row = db.execute("SELECT * FROM offers WHERE id=? AND state IN ('pending','accepted','approving')",
                             (request_id,)).fetchone()
            if not row:
                raise ValueError('request cannot be declined in its current state')
            self._revoke(db, [row], now=now, reason='local_decline', state='declined')
            # OWED TO THE REQUESTER (S2.7, A5), like a delivery report. One that
            # was already approved or being approved owes `failed` instead,
            # which `_revoke` has just recorded and which stands.
            self._outcome(db, request_id, 'declined', now)

    def claim(self, *, session_id, recipient_id, target, command, now=None, cwd=None):
        """Reserve at most one delivery; never reissue a dispatching request."""
        binding = binding_digest(target, command, cwd)
        with self._db() as db:
            hub, now = self._hub_now(now), time.time() if now is None else now
            self._expire(db, now, hub)
            if hub is None:
                return None                         # it waits for the next roster (`hub_time`): what is over would have been run
            selected = db.execute('SELECT target,digest FROM local_binding WHERE singleton=1').fetchone()
            if not selected or (selected['target'], selected['digest']) != (target, binding):
                self._revoke(db, db.execute("SELECT * FROM offers WHERE (state IN ('accepted','approving') OR (state='dispatching' AND delivery_started=0))"),
                             now=now, reason='local_binding_changed')
                return None
            for row in db.execute("SELECT * FROM offers WHERE state='accepted' AND approval_version=3 AND consumption_id IS NOT NULL ORDER BY updated,id"):
                offer = json.loads(row['payload'])
                goal_choice = offer['kind'] == 'goal' and offer['target'] == RECEIVER_TARGET
                if ((offer['session_id'], offer['recipient_id']) != (session_id, recipient_id)
                        or (offer['target'] != target and not goal_choice)):
                    continue
                if row['binding'] != binding or digest(offer) != row['digest']:
                    self._revoke(db, [row], now=now, reason='binding_or_content_changed')
                    continue
                receipt = uuid.uuid4().hex
                self._audit('dispatch_requested', offer, binding=binding)
                db.execute("UPDATE offers SET state='dispatching',receipt=?,updated=?,delivery_started=0 WHERE id=?", (receipt, now, row['id']))
                return {**offer, 'receipt': receipt, 'sha256': row['digest'], 'delivery_target': target,
                        'delivery_sha256': row['delivery_sha256']}
        return None

    def start_delivery(self, request_id, receipt, *, target, command, cwd=None):
        """One durable launch permit for a claimed tuple, even across processes.

        Read the prompt from durable state rather than a mutable prepared tuple.
        Existing in-flight rows from before this marker are never relaunched.
        """
        with self._db() as db:
            row = db.execute("SELECT * FROM offers WHERE id=? AND receipt=? AND state='dispatching' AND delivery_started=0",
                             (request_id, receipt)).fetchone()
            if row is None:
                return None
            selected = db.execute('SELECT target,digest FROM local_binding WHERE singleton=1').fetchone()
            binding = binding_digest(target, command, cwd)
            if not selected or (selected['target'], selected['digest']) != (target, binding) or row['binding'] != binding:
                self._revoke(db, [row], now=time.time(), reason='delivery_binding_changed')
                return None
            offer = validate(json.loads(row['payload']))
            if digest(offer) != row['digest']:
                self._revoke(db, [row], now=time.time(), reason='delivery_content_changed')
                return None
            if row['delivery_sha256'] != delivery_sha256(offer, target):
                self._revoke(db, [row], now=time.time(), reason='delivery_text_changed')
                return None
            self._audit('delivery_started', offer, binding=binding)
            db.execute('UPDATE offers SET delivery_started=1,updated=? WHERE id=?', (time.time(), request_id))
            return {**offer, 'receipt': receipt, 'sha256': row['digest'], 'delivery_target': target,
                    'delivery_sha256': row['delivery_sha256']}

    def finish(self, request_id, receipt, *, delivered, launched=True, now=None):
        """`launched` False: every check failed before the adapter started,
        so nothing reached the agent — `failed`, not `uncertain`."""
        now = time.time() if now is None else now
        with self._db() as db:
            state = 'delivered' if delivered else ('uncertain' if launched else 'failed')
            row = db.execute("SELECT payload,binding FROM offers WHERE id=? AND receipt=? AND state='dispatching'",
                             (request_id, receipt)).fetchone()
            if not row:
                raise ValueError('no matching in-flight delivery')
            self._audit('delivery_result', json.loads(row['payload']), binding=row['binding'],
                        details={'result': state})
            changed = db.execute("UPDATE offers SET state=?,updated=? WHERE id=? AND receipt=? AND state='dispatching'",
                                 (state, now, request_id, receipt)).rowcount
            if not changed:
                raise ValueError('no matching in-flight delivery')
            self._outcome(db, request_id, state, now)

    def record_reply(self, request_id, answer, *, now=None):
        """Keep the receiving agent's one answer in the outbox, then `flush`.

        Only for a request this receiver consumed and launched. The same
        answer again returns the stored key, so a retry is not a second
        answer; a different one is refused here before the hub refuses it.
        """
        check_answer(answer)
        fingerprint = hashlib.sha256(answer.encode('utf-8')).hexdigest()
        moment = time.time() if now is None else now
        with self._db() as db:
            row = db.execute('SELECT * FROM offers WHERE id=?', (request_id,)).fetchone()
            if (not row or row['consumption_id'] is None or not row['delivery_started']
                    or row['state'] not in ('dispatching', 'delivered', 'uncertain')):
                raise ValueError('no delivered remote request with this id')
            if moment > row['updated'] + REPLY_WINDOW:
                raise ValueError('the reply window for this request has closed')
            old = db.execute('SELECT key,sha256 FROM replies WHERE id=?', (request_id,)).fetchone()
            if old:
                if old['sha256'] != fingerprint:
                    raise ValueError('this request already has a different answer')
                return old['key']
            key = secrets.token_urlsafe(24)
            from .held import stamp
            db.execute('INSERT INTO replies(id,key,answer,sha256,sent,updated,kept_at) VALUES (?,?,?,?,0,?,?)',
                       (request_id, key, answer, fingerprint, moment, json.dumps(stamp())))
            return key

    def waiting(self, *, now=None):
        """The requests waiting for this person, for a panel or a notice: ids
        and times. None of the sender's words, which are for `show`.

        `expires_at` IN THIS MACHINE'S TIME, None where the hub's is not known: whoever draws it holds it against their own
        clock, and a machine that is ahead did not show a request that still waited."""
        hub, mine = self._hub_now(now), time.time() if now is None else now
        ahead = _ahead(mine, hub)
        return [{'id': row['id'], 'sender_id': row['sender_id'], 'kind': row['kind'],
                 'expires_at': None if hub is None else row['expires_at'] + ahead}
                for row in sorted(self.list(now=now), key=lambda row: row['expires_at']) if row['state'] == 'pending']

    def remember_sent(self, offer, *, now=None):
        """`expires` is kept in THIS machine's time: the offer's own times are
        the hub's (`remote_cli`), and only ours says when to stop waiting."""
        now = time.time() if now is None else now
        with self._db() as db:
            db.execute('DELETE FROM sent WHERE created<?', (time.time() - MAX_TTL - REPLY_WINDOW,))
            db.execute('INSERT OR IGNORE INTO sent(id,recipient_id,digest,created,expires) VALUES (?,?,?,?,?)',
                       (offer['id'], offer['recipient_id'], digest(offer), now,
                        now + offer['expires_at'] - offer['created_at']))

    def sent_offers(self):
        with self._db() as db:
            return {r['id']: dict(r) for r in db.execute('SELECT * FROM sent ORDER BY created')}

    def owed(self):
        """Reports and replies the hub does not have yet, oldest first."""
        with self._db() as db:
            reports = [dict(r) for r in db.execute(
                'SELECT o.id,o.state,o.key,f.source_seq,f.state AS offer FROM outcomes o LEFT JOIN offers f ON f.id=o.id '
                'WHERE o.sent=0 ORDER BY o.updated,o.id')]
            replies = [dict(r) for r in db.execute(
                'SELECT id,key,answer,updated,kept_at FROM replies WHERE sent=0 ORDER BY updated,id')]
        return reports, replies

    def sent(self, table, request_id, key, *, refused=None):
        """Done with a row: the hub has it, or `refused` names the hub's final
        refusal (kept, so `collab remote reply` can say so)."""
        if table not in ('outcomes', 'replies'):
            raise ValueError('unknown outbox')
        with self._db() as db:
            db.execute(f'UPDATE {table} SET sent=1,refused=? WHERE id=? AND key=?', (refused, request_id, key))

    def reply_state(self, request_id):
        with self._db() as db:
            row = db.execute('SELECT sent,refused FROM replies WHERE id=?', (request_id,)).fetchone()
        if row is None:
            return 'none'
        return ('refused: ' + row['refused']) if row['refused'] else ('sent' if row['sent'] else 'owed')


OFFER_PREFIX = 'Collab remote offer — pending human acceptance; do not execute:\n'


def supports_remote_consent(metadata):
    """Require strong-receiver capability2; terminal-receipt capability1 is legacy."""
    value = metadata.get('remote_consent_version')
    # A2A protobuf Struct round-trips JSON numbers as floats. Exclude bool,
    # strings and every unsupported numeric value, including NaN/infinity.
    return type(value) in (int, float) and value == 2


def event_visible_to_receiver(event, supports_consent):
    """Never replay remote payloads to a downgraded/unknown running client."""
    guarded = (event.text or '').startswith(OFFER_PREFIX) or event.body.get('collab_expected_recipient_id') is not None
    return supports_consent or not guarded


def wire_text(offer):
    """Use the worker's exact-message outbox; no model rewrites the offer."""
    text = OFFER_PREFIX + json.dumps(validate(offer), ensure_ascii=True, sort_keys=True)
    if len(text) > 8000:
        raise ValueError('encoded offer exceeds the exact-message transport limit')
    return text


def _arrived(envelope):
    """When the hub stamped this message, in seconds, or None."""
    try:
        return instant.read(envelope.ts).timestamp()
    except (AttributeError, TypeError, ValueError, OverflowError, OSError):
        return None


def _remember_connection_goal(profile, envelope, *, now=None):
    """The HOST's own connection goal, as the hub offered it to somebody who
    joined (S2.7, A2).

    The hub writes that offer in the host's name; the host's machine never made
    it, so nothing had recorded it as sent, and the outcome the host was told to
    read with `collab remote result` was «not sent from here». Only this kind,
    and only from our own authenticated message: a prompt is recorded by the
    command that offers it, before it leaves."""
    try:
        offer = validate(json.loads(envelope.text[len(OFFER_PREFIX):]))
    except (ValueError, RecursionError):
        return
    if (offer['kind'] == 'goal' and offer['target'] == RECEIVER_TARGET
            and offer['session_id'] == profile.session_id and offer['sender_id'] == profile.participant_id
            and offer['recipient_id'] == envelope.to_id):
        age = max(0.0, (time.time() if now is None else now) - (_arrived(envelope) or 0))
        if age < MAX_TTL + REPLY_WINDOW:        # older, no outcome can still come
            Inbox(profile.dir).remember_sent(offer, now=(time.time() if now is None else now) - age)


def receive_envelope(profile, envelope, *, now=None):
    """Only hub-stamped direct messages can introduce a pending local offer.

    Call after authenticated feed/history ingestion. Legacy messages without
    stable IDs cannot authorize routing by a mutable display name instead.
    A malformed offer raises ValueError for a fixed, content-free diagnostic.
    """
    if envelope.kind != 'chat' or not envelope.text.startswith(OFFER_PREFIX):
        return False
    if envelope.sender_id and envelope.sender_id == profile.participant_id:
        _remember_connection_goal(profile, envelope, now=now)
        return False                            # our own offer, echoed off the feed
    if (type(envelope.seq) is not int or envelope.seq <= 0 or not envelope.sender_id
            or not profile.participant_id or envelope.to_id != profile.participant_id):
        raise ValueError('remote offers require an authenticated direct-message identity')
    if len(envelope.text) > 8000:
        raise ValueError('remote offer exceeds transport limit')
    try:
        value = json.loads(envelope.text[len(OFFER_PREFIX):])
    except (ValueError, RecursionError) as exc:
        raise ValueError('invalid remote offer encoding') from exc
    return Inbox(profile.dir).receive(value, session_id=profile.session_id,
                                      sender_id=envelope.sender_id,
                                      recipient_id=profile.participant_id, now=now, source_seq=envelope.seq,
                                      arrived=_arrived(envelope))


def outcomes(profile, events):
    """The requester's view: hub outcome events for offers recorded as sent
    here, from this participant, to the recorded recipient, for the recorded
    content. Anything else is not shown. An answer stays peer-derived data."""
    mine = Inbox(profile.dir).sent_offers() if Inbox(profile.dir).path.exists() else {}
    rows = {}
    for env in events:
        body = env.body if isinstance(env.body, dict) else {}
        found = body.get('remote_outcome')
        if (env.kind != 'system' or body.get('event') != 'remote-outcome' or not isinstance(found, dict)
                or found.get('state') not in OUTCOME_STATES):
            continue
        sent = mine.get(found.get('offer_id'))
        if (sent is None or found.get('requester_id') != profile.participant_id
                or env.to_id not in (None, '', profile.participant_id)
                or found.get('receiver_id') != sent['recipient_id'] or found.get('offer_digest') != sent['digest']):
            continue
        row = rows.setdefault(sent['id'], {'request_id': sent['id'], 'receiver_id': sent['recipient_id'],
                                           'states': [], 'answer': None})
        if found['state'] not in row['states']:
            row['states'].append(found['state'])
        if found.get('reply_deadline'):
            row['reply_deadline'] = found['reply_deadline']
        if found['state'] == 'answered' and isinstance(found.get('answer'), str):
            row['answer'] = ' '.join(filter(None, (env.mark(), found['answer'])))      # it may have waited there for the host
    for offer_id, sent in mine.items():
        rows.setdefault(offer_id, {'request_id': offer_id, 'receiver_id': sent['recipient_id'],
                                   'states': [], 'answer': None})
    now = time.time()
    for row in rows.values():
        states = row['states']
        row['state'] = ('answered' if 'answered' in states else
                        next((s for s in ('failed', 'uncertain') if s in states), None)
                        or ('delivered' if 'delivered' in states else
                            'approved' if 'approved' in states else
                            'declined' if 'declined' in states else 'offered'))
        # NOBODY HAS TO REPORT AN EXPIRY (S2.7, A5): past it the hub refuses to
        # review the offer at all. A minute's grace for an approval made at the
        # last moment to arrive; if one still does, it is what is shown.
        expires = mine[row['request_id']].get('expires')
        if row['state'] == 'offered' and expires is not None and now > expires + 60:
            row['state'] = 'expired'
        if (row['state'] in ('approved', 'delivered', 'uncertain') and row.get('reply_deadline')
                and now > row['reply_deadline']):
            row['state'] = 'reply-timeout'
    return list(rows.values())
