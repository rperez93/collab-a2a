"""Source-specific usage snapshots. No transcript scraping or guessed allowances."""
from __future__ import annotations
import math
import time

NUMBERS = {'quota_observed_at', 'observed_at', 'tokens_cached', 'tokens_cache_write', 'context_tokens', 'context_limit', 'model_observed_at', 'context_observed_at', 'cost_observed_at', 'tokens_observed_at',
           # when this participant's review loop last looked at everything, by the hub's clock
           'reviewed_at'}
TEXT = {'last_model', 'source', 'cost_kind', 'cost_scope'}
NESTED = {
 'resources': set(),
 'subagents': {'active', 'total', 'source', 'observed_at'},
 'worker': {'enabled', 'running', 'agent', 'model', 'turns', 'attempts', 'pending', 'errors',
            'budget_remaining', 'budget_reset_at', 'awaiting_human', 'awaiting_since', 'awaiting_age', 'dropped_replies',
            'tokens_in', 'tokens_out', 'tokens_cached', 'tokens_cache_write', 'cost_usd', 'cost_kind', 'cost_scope', 'usage_model', 'last_model', 'observed_at', 'source',
            'context_pct', 'context_tokens', 'context_limit', 'quotas', 'quota_scope', 'quota_observed_at',
            'quota_used_pct', 'quota_five_hour', 'quota_seven_day', 'quota_reset_at',
            'model_observed_at', 'context_observed_at', 'cost_observed_at', 'tokens_observed_at'},
}

def number(value):
    try:
        return value if type(value) in (int, float) and math.isfinite(value) and 0 <= value < 10 ** 20 else None
    except OverflowError:
        return None

def mapping(value):
    return value if isinstance(value, dict) else {}


def claude_rate_limits(event):
    """Native stream windows use fractions, including the exact integer one.

    Observed in Claude Code's rate_limit_event: unifiedWindows contains both
    5h and 7d even when the outer warning names only the busiest window.
    """
    from .quotas import _at
    info = mapping(event.get('rate_limit_info', event.get('rateLimitInfo')))
    windows = mapping(info.get('unifiedWindows'))
    if not windows and info.get('rateLimitType'):
        windows = {info['rateLimitType']: info}
    result = {}
    for name, raw in list(windows.items())[:32]:
        raw = mapping(raw)
        value = number(raw.get('utilization'))
        if value is None or value > 1 or name not in ('five_hour', 'seven_day', 'seven_day_opus', 'seven_day_sonnet'):
            continue
        result[name] = {'used_pct': value * 100}
        reset = _at(raw.get('resetsAt'))
        if reset:
            result[name]['resets_at'] = reset
    return result

def extended(data):
    out = {}
    for key in NUMBERS | TEXT:
        value = data.get(key)
        if value is None and key in data:
            out[key] = None
        elif key in NUMBERS and number(value) is not None:
            out[key] = value
        elif key in TEXT and isinstance(value, str):
            from .stats import printable
            out[key] = printable(value)[:150]
    for key, fields in NESTED.items():
        raw = data.get(key)
        if raw is None and key in data:
            out[key] = None
        elif isinstance(raw, dict):
            if key == 'resources':
                from .resources import sanitise
                out[key] = sanitise(raw)
                continue
            if key == 'worker':
                # A fixed allow-list prevents recursive worker/subagent trees.
                # Reuse the ordinary quota parser so nested allowances have the
                # same window/size caps and explicit-empty clearing contract.
                out[key] = worker_report(raw)
                continue
            kept = {}
            for field in fields:
                value = raw.get(field)
                if field in ('enabled', 'running') and isinstance(value, bool):
                    kept[field] = value
                elif field in ('source', 'agent', 'model', 'cost_kind') and isinstance(value, str):
                    from .stats import printable
                    kept[field] = printable(value)[:150]
                elif number(value) is not None:
                    kept[field] = value
            out[key] = kept
    return out

def worker_report(data):
    from .stats import sanitise
    if not isinstance(data, dict):
        return {}
    allowed = {key: value for key, value in data.items() if key in NESTED['worker']
               and key not in ('enabled', 'running', 'quota_scope')}
    out = sanitise(allowed)
    if 'quotas' not in out and number(out.get('quota_used_pct')) is not None:
        out['quotas'] = {'allowance': {'used_pct': out['quota_used_pct']}}
        if out.get('quota_reset_at'):
            out['quotas']['allowance']['resets_at'] = out['quota_reset_at']
    for field in ('turns', 'attempts', 'pending', 'errors', 'budget_remaining', 'budget_reset_at', 'awaiting_human', 'awaiting_since', 'awaiting_age', 'dropped_replies'):
        # Allow-listed worker counters are kept on their own merits: the
        # generic extra-field cap in sanitise must not drop one for another.
        if number(allowed.get(field)) is not None:
            out[field] = allowed[field]
        elif field in out:
            out.pop(field)
    for field in ('enabled', 'running'):
        if isinstance(data.get(field), bool):
            out[field] = data[field]
    if data.get('quota_scope') in ('shared_account', 'independent', 'unknown'):
        out['quota_scope'] = data['quota_scope']
    return out

GROUPS = {
    'model': ('model',), 'context': ('context_pct', 'context_tokens', 'context_limit'),
    'cost': ('cost_usd',), 'tokens': ('tokens_in', 'tokens_out', 'tokens_cached', 'tokens_cache_write'),
}

def stamp_observations(figures, *, now=None):
    out = dict(figures)
    stamp = out.get('observed_at') or (time.time() if now is None else now)
    for group, keys in GROUPS.items():
        if any(key in out for key in keys):
            out.setdefault(group + '_observed_at', stamp)
    return out

def estimate(figures):
    from .runtime_settings import get
    out = dict(figures)
    if out.get('cost_usd') is not None:
        out.setdefault('cost_kind', 'reported')
        return out
    rates = get('stats_prices').get(out.get('model'))
    if not rates or any(number(out.get(k)) is None for k in ('tokens_in', 'tokens_out')):
        return out
    # Canonical input is uncached input; cache counters are separate.
    cost = out['tokens_in'] * rates['input'] + out['tokens_out'] * rates['output']
    for key, rate in (('tokens_cached', 'cached_input'), ('tokens_cache_write', 'cache_write')):
        count = out.get(key, 0)
        if count is None:
            return out  # explicit unknown cache usage cannot be priced as zero
        if count and rate not in rates:
            return out  # absent cache prices cannot be guessed
        cost += count * rates.get(rate, 0)
    out.update(cost_usd=cost / 1_000_000, cost_kind='estimated', cost_scope='session')
    return out

def parse(provider, data):
    """Parse an explicitly scoped provider snapshot supplied by a local adapter.

    Child lists must be complete; partial pages must not claim a total. Provider
    hooks remain opt-in and must select the matching Collab session explicitly.
    """
    if not isinstance(data, dict):
        raise ValueError('provider telemetry must be a JSON object')
    out = {'source': provider, 'observed_at': time.time(), 'cost_scope': 'session'}
    def take(key, value):
        if number(value) is not None:
            out[key] = value
    if provider == 'claude':
        from .stats import collect_quotas
        model = data.get('model', {})
        if isinstance(model, dict):
            out['model'] = model.get('id') or model.get('display_name') or ''
        cost = mapping(data.get('cost'))
        take('cost_usd', cost.get('total_cost_usd'))
        cw = mapping(data.get('context_window'))
        take('context_pct', cw.get('used_percentage'))
        take('context_limit', cw.get('context_window_size'))
        usage = cw.get('current_usage')
        if isinstance(usage, dict) and number(usage.get('input_tokens')) is not None:
            take('context_tokens', sum(usage.get(k, 0) for k in ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens') if number(usage.get(k, 0)) is not None))
        # Statusline totals describe the current context, not lifetime spend.
        if 'rate_limits' in data:
            out['quotas'] = collect_quotas(data)
        if data.get('type') == 'rate_limit_event':
            limits = claude_rate_limits(data)
            if limits:
                out['quotas'] = limits
        # Subagent statusline describes visible tasks, not lifetime children.
        # This documented hook contains only visible subagent rows.
        if isinstance(data.get('tasks'), list):
            tasks = list({t['id']: t for t in data['tasks'] if isinstance(t, dict) and isinstance(t.get('id'), str)}.values())
            out['subagents'] = {'total': len(tasks), 'source': 'claude-visible-agent-tasks', 'observed_at': out['observed_at']}
            if not any(k in data for k in ('context_window', 'cost', 'rate_limits')):
                for key in ('observed_at', 'source', 'cost_scope', 'model'):
                    out.pop(key, None)
            if all(t.get('status') in ('running', 'completed', 'failed', 'killed') for t in tasks):
                out['subagents']['active'] = sum(t['status'] == 'running' for t in tasks)
    elif provider == 'antigravity':
        from .stats import collect_quotas
        model = data.get('model')
        if isinstance(model, dict):
            chosen = model.get('display_name') or model.get('id') or ''
            if chosen:
                out['model'] = str(chosen)[:150]
        cost = mapping(data.get('cost'))
        take('cost_usd', cost.get('total_usd'))
        if 'cost_usd' in out and cost.get('estimated') is True:
            out['cost_kind'] = 'estimated'
        cw = mapping(data.get('context_window'))
        take('context_pct', cw.get('used_percentage'))
        take('context_limit', cw.get('context_window_size'))
        usage = cw.get('current_usage')
        if isinstance(usage, dict) and number(usage.get('input_tokens')) is not None:
            take('context_tokens', sum(usage.get(k, 0) for k in ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens') if number(usage.get(k, 0)) is not None))
        if 'quota' in data:
            collected = collect_quotas(data)
            # Emit an explicit empty `quotas: {}` (which clears hub quotas) ONLY
            # when the payload explicitly supplied an empty dict `quota: {}`, not
            # when `quota` was null or unparseable noise.
            if collected or data.get('quota') == {}:
                out['quotas'] = collected
        elif mapping(data.get('command')).get('name') == 'usage':
            from .quotas import antigravity_quotas
            limits = antigravity_quotas(data)
            if limits:
                out['quotas'] = limits
        if isinstance(data.get('subagents'), list):
            subs = [s for s in data['subagents'] if isinstance(s, dict)]
            out['subagents'] = {'total': len(subs), 'source': 'antigravity-statusline', 'observed_at': out['observed_at']}
            if not any(k in data for k in ('context_window', 'cost', 'quota')) and 'model' not in out:
                for key in ('observed_at', 'source', 'cost_scope'):
                    out.pop(key, None)
            if all(s.get('status') in ('running', 'completed', 'failed', 'killed') for s in subs):
                out['subagents']['active'] = sum(s['status'] == 'running' for s in subs)
    elif provider == 'cursor':
        usage = mapping(data.get('usage'))
        for key, native in (('tokens_in', 'inputTokens'), ('tokens_out', 'outputTokens'), ('tokens_cached', 'cacheReadTokens'), ('tokens_cache_write', 'cacheWriteTokens')):
            take(key, usage.get(native))
        cost = mapping(data.get('cost'))
        if number(cost.get('chargedCents')) is not None:
            take('cost_usd', cost['chargedCents'] / 100)
        # runs are components of usage; never add them to the aggregate again.
    elif provider == 'codex':
        params = mapping(data.get('params', data))
        usage = mapping(params.get('tokenUsage', params))
        total = mapping(usage.get('total'))
        for key, native in (('tokens_in', 'inputTokens'), ('tokens_out', 'outputTokens'), ('tokens_cached', 'cachedInputTokens')):
            take(key, total.get(native))
        if 'tokens_in' in out and 'tokens_cached' in out:
            out['tokens_in'] = max(0, out['tokens_in'] - out['tokens_cached'])
        last = mapping(usage.get('last'))
        take('context_tokens', last.get('totalTokens'))
        take('context_limit', usage.get('modelContextWindow'))
        children = data.get('children')
        if isinstance(children, list) and data.get('children_complete') is True:
            out['subagents'] = {'total': len(children), 'source': 'codex-thread-list', 'observed_at': out['observed_at']}
            # A different app-server instance cannot prove live activity.
    elif provider == 'opencode':
        messages = data.get('messages')
        if isinstance(messages, list) and data.get('messages_complete') is True:
            seen = set()
            rows = []
            for message in messages:
                row = mapping(message.get('info', message)) if isinstance(message, dict) else {}
                if row.get('role') == 'assistant' and row.get('id') and row['id'] not in seen:
                    rows.append(row); seen.add(row['id'])
            for key, native in (('tokens_in', 'input'), ('tokens_out', 'output')):
                if rows and all(number(mapping(r.get('tokens')).get(native)) is not None for r in rows):
                    take(key, sum(r['tokens'][native] for r in rows))
            for key, native in (('tokens_cached', 'read'), ('tokens_cache_write', 'write')):
                if rows and all(number(mapping(mapping(r.get('tokens')).get('cache')).get(native)) is not None for r in rows):
                    take(key, sum(r['tokens']['cache'][native] for r in rows))
            if rows and all(number(r.get('cost')) is not None for r in rows):
                take('cost_usd', sum(r['cost'] for r in rows))
        children = data.get('children')
        if isinstance(children, list) and data.get('children_complete') is True:
            out['subagents'] = {'total': len(children), 'source': 'opencode-session-children', 'observed_at': out['observed_at']}
            statuses = mapping(data.get('statuses'))
            if all(isinstance(c, dict) and mapping(statuses.get(c.get('id'))).get('type') in ('busy', 'retry', 'idle') for c in children):
                out['subagents']['active'] = sum(mapping(statuses[c['id']]).get('type') in ('busy', 'retry') for c in children)
    else:
        raise ValueError('provider must be codex, claude, antigravity, opencode or cursor')
    if 'quotas' in out:
        out['quota_observed_at'] = time.time()
    if isinstance(data.get('model'), str):
        out['model'] = data['model'][:150]
    if out.get('context_limit') and 'context_tokens' in out and 'context_pct' not in out:
        out['context_pct'] = min(100, out['context_tokens'] * 100 / out['context_limit'])
    out = estimate(out)
    if not any(key in out for keys in GROUPS.values() for key in keys):
        for key in ('observed_at', 'source', 'cost_scope'):
            out.pop(key, None)
    if 'cost_usd' not in out:
        out.pop('cost_scope', None)
    return stamp_observations(out)
