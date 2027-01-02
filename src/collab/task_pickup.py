"""Wake the decision maker, never reserve free-text-dependent work for it.

Use the existing local snapshot, not another network poll. One leased notice
ledger is shared by monitors and wake delivery so two consumers cannot spend
two turns on the same opportunity. No peer-supplied prose enters the prompt.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import sqlite3
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path

from .worker_notices import _db as _notice_db, _load, _save


#: How long a ledger COMMIT waits for a reader to let go. Taking the write lock
#: still fails AT ONCE when another claimant holds it — that claimant is the
#: one ringing the doorbell, and the daemon calls this on its event loop — but
#: a commit needs the exclusive lock, and with no wait at all it failed the
#: instant any other connection held a SHARED one: including the losing
#: claimant's own momentary read on its way to being refused. Both claimants
#: then came back empty and nobody was woken. Measured under CPU stress (the
#: test niced to 19 under 28 busy loops): 12 lost doorbells in 6,000 races
#: with no wait, 0 in 3,000 with this one. A reader holds
#: its lock for microseconds; one that never lets go costs this much on EVERY
#: check that finds an opportunity — each heartbeat while there is work to
#: offer — never more per check, and never SQLite's ten-second default.
COMMIT_WAIT = 0.05


@contextmanager
def _db(root):
    with _notice_db(root, 'task-pickup-notices.db', timeout=0) as db:
        db.execute(f"PRAGMA busy_timeout = {int(COMMIT_WAIT * 1000)}")
        yield db


def _read(path):
    # Snapshots are normally tiny regular files. A FIFO or oversized replacement
    # must not block the heartbeat or allocate an unbounded JSON document.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            return {}
        raw = stream.read(2 * 1024 * 1024 + 1)
        return json.loads(raw) if len(raw) <= 2 * 1024 * 1024 else {}


def _fresh(value, now, age):
    return type(value) in (int, float) and 0 <= now - value <= age


# Match the board's open-task definition. Unknown states still count as work;
# only explicit terminal outcomes release an owner's pickup eligibility.
_TERMINAL = frozenset({'TASK_STATE_COMPLETED', 'TASK_STATE_CANCELED',
                       'TASK_STATE_FAILED', 'TASK_STATE_REJECTED'})


def _board(snapshot):
    batch = snapshot.get('batch') or {}
    me = snapshot.get('you')
    tasks = snapshot.get('tasks', [])
    if (not batch.get('id') or not me or len(tasks) > 4096
            or len(snapshot.get('participants', [])) > 1024):
        return None
    archived = {p['id'] for p in snapshot.get('projects', [])
                if p.get('archived_at') is not None}
    # A PROJECT THAT IS NOT LISTED IS NOT KNOWN TO BE OPEN, where the hub says that there are more than it lists.
    listed = ({p['id'] for p in snapshot.get('projects', [])} | {None, ''}) if snapshot.get('projects_more') else None
    candidates = sorted(t['id'] for t in tasks if t.get('batch') == batch['id']
                        and t.get('state') == 'TASK_STATE_SUBMITTED'
                        and not t.get('owner') and t.get('project') not in archived
                        and (listed is None or t.get('project') in listed))
    # THE HUB LISTS THE READER'S OWN FIRST, so of a board too large for the roster nothing is missing here but where it says so.
    own_work = bool(snapshot.get('own_tasks_more')) or any(
        t.get('owner') == me and t.get('state') not in _TERMINAL for t in tasks)
    return batch['id'], candidates, own_work


def join_offer(snapshot):
    """An immediate foreground offer, never an assumption of idle capacity.

    Called with the authenticated join response/current snapshot, not a quiet
    socket or cached status. No peer title/detail becomes an instruction.
    """
    from .runtime_settings import get
    if not get('task_auto_pickup'):
        return None
    try:
        board = _board(snapshot)
        if board is None:
            return None
        _, candidates, own_work = board
        if not candidates or own_work:
            return None
        return (f'Batch work available: {len(candidates)} unclaimed task(s). '
                'If ready for work within the accepted goal, run `collab task list --open`, '
                'inspect dependencies and ownership, then claim a suitable task now; '
                'do not wait for the lead. Split large tasks into bounded deliverables. '
                'Recheck ownership on a claim conflict. This offer does not reserve work '
                'or imply spare capacity.')
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None


def completion_offer(root, task_id):
    """Reuse a fresh cached board after a confirmed terminal task update."""
    from .runtime_settings import get
    try:
        snapshot = _read(Path(root) / 'snapshot.json')
        if not _fresh(snapshot.get('fetched_at'), time.time(),
                      get('participant_stale_after')):
            return None
        snapshot = {**snapshot, 'tasks': [t for t in snapshot.get('tasks', [])
                                         if t.get('id') != task_id]}
        return join_offer(snapshot)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        return None


def opportunity(root, now):
    from .runtime_settings import get
    from .capacity import estimate_capacity
    if not get('task_auto_pickup'):
        return None
    try:
        snapshot = _read(Path(root) / 'snapshot.json')
        status = _read(Path(root) / 'status.json')
        age = get('participant_stale_after')
        if (status.get('state') != 'live'
                or not _fresh(status.get('heartbeat'), now, age)
                or not _fresh(snapshot.get('fetched_at'), now, age)):
            return None
        board = _board(snapshot)
        if board is None:
            return None
        batch_id, candidates, own_work = board
        if not candidates:
            return None
        activity = status.get('activity') or {}
        state = activity.get('state')
        idle = (state == 'idle' and not own_work
                and _fresh(activity.get('since'), now, 365 * 86400)
                and now - activity['since'] >= get('task_pickup_idle_delay'))
        spare = False
        if state in ('working', 'idle'):
            person = next((p for p in snapshot.get('participants', [])
                           if p.get('id') == snapshot.get('you_id')), {})
            stats = person.get('stats') or {}
            children = stats.get('subagents') or {}
            if (type(children.get('active')) is int
                    and _fresh(children.get('observed_at'), now, 120)):
                estimate = estimate_capacity(stats, active_children=children['active'], now=now)
                spare = (estimate.get('maximum_additional_children') or 0) > 0
        # An idle main always observes its configured delay, even if its child
        # budget is positive; capacity is an independent trigger while working.
        reason = 'idle' if idle else 'capacity' if spare and state == 'working' else None
        if reason is None:
            return None
        fingerprint = hashlib.sha256(json.dumps([batch_id, candidates, reason]).encode()).hexdigest()
        # THE STRETCH this is said in: since when it is idle, or at the work it is at. It
        # moves when the agent says it does something else, and not when it says the same again.
        return fingerprint, len(candidates), activity.get('since')
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None


def _claim(root, *, now=None, lease=120):
    from .runtime_settings import get
    now = time.time() if now is None else now
    found = opportunity(root, now)
    if found is None:
        return None
    fingerprint, count, since = found
    with _db(root) as db:
        prior = _load(db)
        if prior.get('token') and prior.get('lease_until', 0) > now:
            return None
        same = prior.get('fingerprint') == fingerprint
        repeat = get('task_pickup_repeat')
        # ONCE IN A STRETCH OF IDLENESS, unless somebody has set how often. Every five minutes, as it
        # was, one task that nobody took was a turn of the agent's six times in half an hour, and the
        # second told it nothing that the first had not. A ledger from before this says no stretch:
        # what it delivered last was in this one.
        if same and repeat is None and prior.get('since', since) == since:
            return None
        gap = repeat if same and repeat is not None else 30
        if 'delivered_at' in prior and now - prior['delivered_at'] < gap:
            return None
        token = uuid.uuid4().hex
        prior.update(token=token, lease_until=now + lease, claimed_fingerprint=fingerprint, claimed_since=since)
        _save(db, prior)
    return {'token': token, 'text': (
        f'Collab batch: {count} unclaimed task(s) may be available. '
        'Run `collab batch status` and `collab task list --open`. Inspect task details, '
        'dependencies and current ownership; claim suitable work within the accepted goal '
        'before editing. Recheck that you are idle or have fresh, explicitly allowed native '
        'teammate capacity. Do not interrupt current work, claim blocked work, or assume '
        'unknown capacity is free. If another participant claims it first, choose another task.')}


def _commit(root, token, *, now=None):
    with _db(root) as db:
        state = _load(db)
        if state.get('token') != token:
            return False
        state.update(fingerprint=state.pop('claimed_fingerprint'), since=state.pop('claimed_since', None),
                     delivered_at=time.time() if now is None else now, token='', lease_until=0)
        _save(db, state)
        return True


def _release(root, token):
    with _db(root) as db:
        state = _load(db)
        if state.get('token') == token:
            state.update(token='', lease_until=0)
            _save(db, state)


# A monitor can be killed while holding a transaction. The heartbeat must never
# spend SQLite's ten-second busy timeout waiting for its notice ledger: skip the
# contested operation and retry on a later check, retaining the lease meanwhile.
# A successful external delivery cannot be undone if its bookkeeping meets a
# transient writer. Retain its token and retry on the next poll rather than
# releasing the lease and immediately spending another coding turn. Each daemon
# uses one root; cap this cache for embedders that switch profiles repeatedly.
_pending_commits = OrderedDict()


def claim(root, *, now=None, lease=120):
    key = str(Path(root).resolve())
    try:
        if key in _pending_commits:
            token, delivered_at = _pending_commits[key]
            _commit(root, token, now=delivered_at)
            _pending_commits.pop(key, None)
        return _claim(root, now=now, lease=lease)
    except sqlite3.OperationalError:
        return None


def commit(root, token, *, now=None):
    key = str(Path(root).resolve())
    try:
        result = _commit(root, token, now=now)
        _pending_commits.pop(key, None)
        return result
    except sqlite3.OperationalError:
        _pending_commits[key] = (token, time.time() if now is None else now)
        while len(_pending_commits) > 64:
            _pending_commits.popitem(last=False)
        return False


def release(root, token):
    pending = _pending_commits.get(str(Path(root).resolve()))
    if pending and pending[0] == token:
        return
    try:
        _release(root, token)
    except sqlite3.OperationalError:
        pass
