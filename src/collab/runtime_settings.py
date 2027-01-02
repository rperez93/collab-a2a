"""Validated operational settings, read again at each operation boundary."""
from __future__ import annotations
import json
import math

from .team_settings import (DEFAULT_TERMINAL_LAYOUT, parse_launch_profiles, parse_agent_names, parse_team,
                            parse_team_remote, parse_terminal_backend, parse_terminal_layout)

FIELDS = ('model', 'context', 'quota', 'cost', 'subagents', 'worker', 'location')

def _integer(low, high):
    def parse(value):
        if isinstance(value, bool):
            raise ValueError('expected a whole number')
        number = int(str(value))
        if not low <= number <= high:
            raise ValueError(f'expected {low} through {high}')
        return number
    return parse

def _percent(value):
    if isinstance(value, bool):
        raise ValueError('expected percent from 0 through 100')
    number = float(value)
    if not math.isfinite(number) or not 0 <= number <= 100:
        raise ValueError('expected percent from 0 through 100')
    return number

def _bool(value):
    from .config import _as_bool
    return _as_bool(str(value))

def _fields(value):
    fields = value if isinstance(value, list) else str(value).replace(',', ' ').split()
    if any(item not in FIELDS for item in fields) or len(set(fields)) != len(fields):
        raise ValueError('use each field at most once: ' + ', '.join(FIELDS))
    return list(fields)

def _text(value):
    if not isinstance(value, str) or len(value) > 8000:
        raise ValueError('expected text of at most 8000 characters')
    return value

def _model(value):
    import re
    if not isinstance(value, str) or (value and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}", value)):
        raise ValueError("expected a model identifier or empty")
    return value

def _worker_agent(value):
    # The named providers are still PARSED, and that is deliberate (R3.8): `get`
    # answers the default for a value the parser rejects, so rejecting a stored
    # `codex` would have quietly turned it into `auto` — a silent realignment,
    # and the hold the participant is owed would never be noticed. They no
    # longer choose: collab.worker holds a participant whose own CLI differs.
    if value not in ("auto", "codex", "claude", "agy"):
        raise ValueError("expected auto; codex, claude or agy only restrict workers to that coding agent")
    return value

def _dashboard_layout(value):
    """A validated layout record, or None for «unset – follow the watch settings».

    Unset is None and not an empty record on purpose: `client.layout.load`
    reads a missing value as «use `watch_layout` and its neighbours», which is
    what every existing user has, and an empty tree would be a layout that
    shows nothing.
    """
    from .client.layout import LayoutError, LayoutRecord
    data = json.loads(value) if isinstance(value, str) and value.strip() else (None if isinstance(value, str) else value)
    if data is None:
        return None
    try:
        return LayoutRecord.from_dict(data).to_dict()
    except LayoutError as error:
        raise ValueError(str(error)) from None

def _scene_name(value):
    """A name, and not whether there is such a scene: that is asked of the file each time it is drawn."""
    from .client.script_panels import NAME
    if not isinstance(value, str) or NAME.fullmatch(value) is None:
        raise ValueError('expected the name of a scene: a-z, 0-9, _ and -, at most 32')
    return value

def _review_interval(value):
    """0 turns the periodic review off; otherwise 15 to 900 seconds (plan 4.4).

    A value in between is refused here, where the person typing it is told,
    and not clamped: `collab config set … 5` answering «set» while the daemon
    quietly ran at 15 would be a setting that does not do what it shows. (The
    review loop clamps what it is handed all the same – `review_loop.interval`
    – so a config file edited by hand cannot make it spin.)"""
    if isinstance(value, bool):
        raise ValueError('expected 0 (off) or a number of seconds from 15 through 900')
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):      # a 400-digit integer overflows
        raise ValueError('expected 0 (off) or a number of seconds from 15 through 900') from None
    if not math.isfinite(number) or not (number == 0 or 15 <= number <= 900):
        raise ValueError('expected 0 (off) or a number of seconds from 15 through 900')
    return int(number) if number == int(number) else number

def _account_label(value):
    """Empty (not said), or an id: a letter or digit, then letters, digits and
    `_ . : -`, at most 64 characters – what the hub and the roster carry."""
    import re
    if not isinstance(value, str) or (value and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", value)):
        raise ValueError('expected empty, or a label of letters, digits and _ . : - (at most 64, '
                         'starting with a letter or digit)')
    return value

def _goal_delivery(value):
    if value not in ('native', 'typed'):
        raise ValueError('expected native or typed')
    return value

def _daemon_answers(value):
    if value not in ('off', 'count', 'on'):
        raise ValueError('expected off, count or on')
    return value

def _on_or_off(value):
    if value not in ('off', 'on'):
        raise ValueError('expected off or on')
    return value

def _share_threads(value):
    if value == 'work':
        raise ValueError('work is not offered: it would have collab read the history of your CLI, and it reads none; '
                         'none, or excerpt (you name each piece of text by `collab thread share`)')
    if value not in ('none', 'excerpt'):
        raise ValueError('expected none or excerpt')
    return value

def _reasoner(value):
    if value not in ('off', 'cli'):
        raise ValueError('expected off or cli')
    return value

def _reasoner_model(value):
    """Empty (the worker's model for this participant's CLI), or a model name."""
    if value == '':
        return value
    return _model(value)

def _refine(value):
    if value not in ('off', 'first-pass'):
        raise ValueError('expected off or first-pass')
    return value

def _orchestrator_name(value):
    # Imported when asked: the module loads `names` only, and this registry is
    # read by commands that must start in milliseconds.
    from .client import orchestrator_name
    return orchestrator_name.parse(value)

def _assign(value):
    if value not in ('session', 'off', 'running', 'start'):
        raise ValueError('expected session, off, running or start')
    return value

def _orchestration_mode(value):
    if value not in ('shared', 'single'):
        raise ValueError('expected shared or single')
    return value

def _background(value):
    if value not in ('theme', 'none', 'matrix', 'image'):
        raise ValueError('expected theme, none, matrix or image')
    return value

def _image_path(value):
    from pathlib import Path
    if value == '':
        return ''
    if not isinstance(value, str) or len(value) > 4096 or '\x00' in value:
        raise ValueError('expected a local PNG/JPEG path')
    path = Path(value).expanduser()
    if not path.is_absolute() or path.suffix.lower() not in ('.png', '.jpg', '.jpeg'):
        raise ValueError('expected an absolute local PNG/JPEG path')
    return str(path)

def _prices(value):
    data = json.loads(value) if isinstance(value, str) else value
    if not isinstance(data, dict) or len(data) > 100:
        raise ValueError('expected a JSON map of at most 100 exact model names')
    allowed = {'input', 'output', 'cached_input', 'cache_write'}
    for model, rates in data.items():
        if not isinstance(model, str) or len(model) > 150 or not isinstance(rates, dict) or not {'input', 'output'} <= rates.keys() or rates.keys() - allowed:
            raise ValueError('each model needs input/output USD per million tokens; optional cached_input/cache_write')
        for rate in rates.values():
            if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not math.isfinite(rate) or rate < 0:
                raise ValueError('prices must be finite nonnegative numbers')
    return data

# Safety bounds and authentication policy are deliberately not settings.
SPECS = (
 ('watch_participant_fields', list(FIELDS), _fields, 'participant details to show, in order'),
 ('watch_participant_details', False, _bool, 'expand participant details initially'),
 ('watch_background', 'theme', _background, 'participant background: theme, none, matrix or image'),
 ('watch_background_image', '', _image_path, 'absolute local PNG/JPEG background path'),
 ('watch_background_dim', 85, _integer(0, 100), 'background dim percentage; 100 hides it'),
 ('watch_background_fps', 2, _integer(1, 4), 'Matrix frames per second; capped by the viewer refresh'),
 ('watch_reduced_motion', False, _bool, 'freeze decorative animation on its first frame'),
 ('stats_auto_setup', True, _bool, 'set up participant telemetry automatically on host, join and daemon start'),
 ('participant_refresh_interval', 3, _integer(1, 300), 'seconds between independent participant refreshes'),
 ('participant_stale_after', 30, _integer(5, 3600), 'age in seconds after which roster connectivity is unknown'),
 ('stats_stale_after', 1800, _integer(10, 86400), 'usage observation age in seconds before showing stale'),
 ('stats_prices', {}, _prices, 'exact model prices in USD per million tokens; estimates only'),
 ('attention_settle', 20, _integer(0, 3600), 'seconds to collect a burst before an inbox notice'),
 ('attention_gap', 90, _integer(1, 86400), 'minimum seconds between inbox notices'),
 ('task_auto_pickup', True, _bool, 'notify the coding agent about suitable unclaimed batch work'),
 ('task_pickup_idle_delay', 300, _integer(0, 86400), 'continuous idle seconds before a batch pickup notification'),
 # NOT SET by default: an unchanged list is offered once in a stretch of idleness (`task_pickup._claim`).
 ('task_pickup_repeat', None, _integer(15, 86400), 'seconds before repeating an unchanged batch pickup notification; not set, it is given once and again only when the list changes or the agent has worked and is idle anew'),
 ('share_skill_list', True, _bool, 'publish installed skill names and one-line descriptions to the session'),
 # THE MACHINE'S, and none as shipped. It opens a command and starts nothing: whatever is shared is typed, and shown first.
 ('share_threads', 'none', _share_threads, 'whether words of a conversation may be given to members of the session from this machine: none, or excerpt (exactly the text named by collab thread share, each time, shown before it goes); any program that runs as you, an agent too, can then do both steps alone, and can set this; collab itself reads no CLI history'),
 ('worker_auto_start', True, _bool, 'enable a worker on session setup unless explicitly turned off'),
 ('worker_agent', 'auto', _worker_agent, 'auto runs each worker on its participant\'s own coding agent (none when unrecognised); codex, claude or agy never select another agent, a different participant is held with one notice'),
 ('worker_turn_gap', 5, _integer(1, 3600), 'minimum seconds between conversation worker turns'),
 ('worker_timeout', 60, _integer(1, 600), 'deadline in seconds for a conversation worker call'),
 ('worker_max_attempts', 60, _integer(1, 10000), 'maximum model calls in each worker budget window'),
 ('worker_budget_window', 3600, _integer(60, 86400), 'rolling worker budget window in seconds'),
 ('worker_retry_delay', 30, _integer(1, 3600), 'seconds before retrying worker or delivery failures'),
 ('worker_delivery_timeout', 15, _integer(1, 120), 'deadline in seconds for publishing a worker reply'),
 ('worker_delivery_batch', 4, _integer(1, 32), 'maximum queued replies delivered per worker pass'),
 ('worker_page_size', 24, _integer(1, 200), 'maximum inbox events examined per worker turn'),
 ('worker_notice_repeat', 300, _integer(15, 86400), 'seconds before repeating an unresolved worker notice'),
 ('worker_notice_gap', 15, _integer(1, 3600), 'minimum seconds between changed worker notices'),
 ('worker_codex_model', 'gpt-5.6-luna', _model, 'default Codex conversation model; next default-model turn'),
 ('worker_claude_model', 'claude-haiku-5-5', _model, 'default Claude conversation model; next default-model turn'),
 ('worker_agy_model', 'gemini-4-hydrogen-low', _model, 'default Antigravity conversation model; next default-model turn'),
 ('worker_opencode_model', '', _model, 'default OpenCode conversation model; empty requires explicit model'),
 ('worker_cursor_model', '', _model, 'default Cursor conversation model; empty requires explicit model'),
 ('rules_text', '', _text, 'local replacement briefing; empty uses shipped rules, next rules read'),
 ('worker_instructions', '', _text, 'additional local conversation guidance, read on each worker turn'),
 ('delegation_max_children', 0, _integer(0, 10000), 'native child concurrency limit; zero means unknown'),
 ('delegation_reserve_pct', 20, _percent, 'percentage points reserved in every applicable quota window'),
 ('delegation_cost_per_child_pct', 0, _percent, 'calibrated percentage points per child; zero means uncalibrated'),
 # THE TEAM, and how this machine starts it. Machine-scoped on purpose (none is in
 # `config.AGENT_KEYS`): which programs run here, and with which command, is one
 # decision for the machine, never one agent's and never a peer's. See team_settings.
 ('team', [], parse_team, 'local CLIs in your team and what a bare `collab` does with each: a JSON list of {slot, agent, launch, wake_on}; wake_on names what may wake that agent (goal, direct, mention, blocker, review, or none), and a slot without it is woken for everything'),
 # NAMES FOR THE AGENTS COLLAB STARTS (the owner's addition of 2026-12-22). A
 # setting of the MACHINE, not of one agent: a slot says what is started, a
 # name only what it is called, and the list is whoever owns the machine's.
 # Empty, the default, changes nothing and writes nothing.
 ('agent_names', [], parse_agent_names, 'names for the agents collab starts on this machine, in order: a JSON list; each slot takes the first that nobody in the session has and keeps it; empty calls an agent after its slot'),
 ('team_remote', [], parse_team_remote, 'teammates expected from other machines; display only, never a permission'),
 ('launch_profiles', {}, parse_launch_profiles, 'the command this machine runs for an agent kind or a named profile; never shared with peers'),
 ('terminal_backend', 'auto', parse_terminal_backend, 'where collab opens agent windows: auto, tmux or none'),
 ('terminal_layout', dict(DEFAULT_TERMINAL_LAYOUT), parse_terminal_layout, 'agent window layout per backend: tmux windows, tiled or focus'),
 ('dashboard_layout', None, _dashboard_layout, 'how the dashboard arranges its panels: a JSON tree of rows/columns splits whose sizes sum to 100, plus hidden panels; unset follows watch_layout'),
 ('dashboard_scene', 'team-map', _scene_name, 'what the SCENE panel draws: a built-in (team-map, task-flow, quiet) or the name of a file of your own in scenes/ beside config.json; collab scene use NAME checks the file first'),
 ('launch_on_bare_command', True, _bool, 'let a bare `collab` on a terminal offer to start the configured team; off always prints the overview'),
 # Read ONCE, when this machine CREATES a session. A session's mode then lives
 # in the session's own policy record; changing this setting later does not
 # change a running session, and a machine that joins adopts the session's.
 ('orchestration_mode', 'shared', _orchestration_mode, 'how a session you create is orchestrated: shared (every participant has equal planning rights) or single (you are the orchestrator); read when the session is created'),
 ('diagnostics_trace', False, _bool, 'record linked operation traces: ids, durations and classes, never content'),
 # How often THIS machine's daemon looks over the participants it reviews
 # (plan 4.4). Applied live. Zero turns the periodic pass off – and then the
 # daemon says so in its capabilities, so nobody counts it as a reviewer.
 # A LABEL, chosen here, for the provider account this machine's agents use.
 # Two machines that set the same one are counted as one account by the
 # reasoning budget and by anybody choosing who can take work. Never the
 # account's real name: it is published to the session.
 ('orchestration_account', '', _account_label, 'a label of your choosing for the provider account this machine\'s agents use, published to the session so that machines sharing one account are counted once; empty says nothing'),
 # WHETHER THIS DAEMON ANSWERS, WITH NO MODEL, the few questions it can tell
 # by their form – a typed `collab inquire`, or a whole message equal to a
 # fixed sentence. ON by default, as the owner decided on 2026-12-24: each
 # was a worker turn, and what is said is on the roster for the asker to read
 # already. `count` answers nothing and says how often such questions come.
 ('orchestration_daemon_answers', 'on', _daemon_answers, 'whether this daemon answers four routine questions itself, with no model, while a conversation worker is on (what are you working on, are you there, what do you hold, how much quota is left): on (each answer says that the listener gave it); count (answer nothing, write only how many of each kind came to worker.log); off (the worker is given them all)'),
 # A GOAL OF THE USER'S AS CLAUDE CODE'S OWN `/goal` (`client/native_goal.py`).
 # Native by default, as the owner decided on 2026-12-22, and only where all of
 # it is known: their own orchestrator, an idle Claude Code, its status line.
 # It costs more than a line: the agent works on until the goal is met.
 ('goal_delivery', 'native', _goal_delivery, "how this machine gives a goal of its user's own to a Claude Code agent: native (as its own /goal, so that it works on, turn after turn, until the goal is met, and a small model is asked after each turn whether it is) or typed (a line to read, as every other goal and every other agent gets)"),
 ('orchestration_review_interval_seconds', 60, _review_interval, 'how often this daemon reviews the participants assigned to it, in seconds: 15 to 900, or 0 to turn the periodic review off; no model is called by the pass itself'),
 # THE ONE PLACE A MODEL MAY BE CALLED BY THE DAEMON ITSELF (plan R3.6, R3.7):
 # a reasoning turn over findings the review loop could not settle with a
 # fixed question. OFF by default, and off it starts no program and reserves
 # nothing at the hub (held by a test over 100 passes). `cli` runs THIS
 # participant's own CLI – never another provider's – with the worker's
 # isolation flags and no tools. MEASURED with one paid turn per CLI on
 # 2026-12-22 (docs/settings.md has the table): claude's own prompt took
 # 2,400–3,900 tokens, codex's 6,800–8,300, agy's about 32,000 – so under the
 # 8,000 cap a turn fits on Claude Code only, codex is told «no room» before
 # anything is reserved, and agy is not run at all (it offers the model 60
 # tools and keeps a transcript outside the scratch folder).
 ('orchestration_reasoner', 'off', _reasoner, 'whether this daemon may ask a model about a stalled goal that a fixed question did not settle: off, or cli (this participant\'s own CLI, no tools, one bounded turn at a time, paid from the session\'s reasoning budget); Claude Code participants only today – codex\'s own prompt leaves no room under the cap and agy is not run; next turn; off unless switched on; any program running as you can switch it on, and what it can then spend is bounded by the session\'s reasoning turns an hour'),
 # A DEBATE'S SUMMARY (`client/debate_summary.py`), decided for the owner on 2026-12-24 from «Add the summary as
 # well»: a switch of its own, since the one above is for turns about goals. OFF until it has run with a real turn.
 ('orchestration_debate_summary', 'on', _on_or_off, 'whether this machine\'s listener, when a debate that it put to somebody goes round, posts one summary of it by one model turn (the open question, the views, what is agreed, what would settle it): off or on; one a thread, paid by this machine\'s CLI from its account\'s reasoning turns an hour; Claude Code participants only, never a private room; none where orchestration_reasoner was set to off'),
 ('orchestration_model', '', _reasoner_model, 'the model a reasoning turn asks for; empty uses the conversation worker\'s model for this participant\'s CLI; next turn'),
 # The plan's caps for one turn (8,000 in, 1,000 out) are the contract's
 # ceilings: a higher value is refused here and held there. A LOWER input
 # cap leaves room for fewer findings – 4,500 are set aside for claude's
 # own prompt (a seventh over the highest reading) before our text is
 # counted, a byte to a token; codex's own takes 9,500 and leaves none. The
 # output cap is asked for in words, and Claude Code held to more than that (`cli_reasoner.OUTPUT_CEILING`): codex takes no limit,
 # so a longer answer is refused after it was paid for.
 ('orchestration_turn_input_tokens', 8000, _integer(1000, 8000), 'the most input one reasoning turn may be sized for, in tokens: 1000 through 8000; 4,500 are set aside for claude\'s own prompt, so a lower value fits fewer findings, and codex\'s own leaves no room at any value; next turn'),
 ('orchestration_turn_output_tokens', 1000, _integer(100, 1000), 'the most output one reasoning turn is asked to produce, in tokens: 100 through 1000; asked for in words, and Claude Code is held to 4,000 besides; next turn'),
 # THE MOST THIS MACHINE LETS ITS ACCOUNT SPEND (`client/machine_budget.py`), over all its reasoning turns. In shared mode any
 # member's human may raise the session's limits; nobody but this machine's owner raises these. 16,000 out and not 12,000: a turn
 # is counted at the 4,000 it is held to. The ceilings are 1,440 turns' worth, as the policy's are.
 ('orchestration_hour_input_tokens', 96_000, _integer(0, 11_520_000), 'the most input all reasoning turns of this machine together may use in an hour, in tokens: 0 (none) through 11520000; a session\'s policy can only allow less; a turn counts in full until it reports what it used; next turn'),
 ('orchestration_hour_output_tokens', 16_000, _integer(0, 5_760_000), 'the most output all reasoning turns of this machine together may use in an hour, in tokens: 0 (none) through 5760000; a turn counts as 4,000 until it reports what it used, so under 4,000 none starts; a session\'s policy can only allow less; next turn'),
 # A FIRST PASS OVER A REQUEST ADDRESSED TO THIS PARTICIPANT (plan R3.13): one
 # bounded turn that either settles a short, clear request into its goal or
 # asks its one question, WITHOUT waking the handler's agent. Its own switch,
 # because agreeing to have stalled goals judged is not agreeing to this:
 # somebody's words become a goal that runs. It needs `orchestration_reasoner`
 # on as well; with either off, a hundred requests leave the same lines and
 # files byte for byte (held by a test). Only where the requester could have
 # committed that goal themselves under the session's policy – so the turn
 # grants nobody anything – and that rule is the owner's still to confirm.
 # What no check catches: a model that misreads a clear request.
 ('orchestration_refine', 'off', _refine, 'whether a request addressed to this participant gets a first pass by a model before its agent is woken: off, or first-pass (short requests only – about 1,800 bytes on Claude Code; one question at most; needs orchestration_reasoner on; the request\'s text goes to this participant\'s own provider); applied live; off unless switched on; any program running as you can switch it on, and what it can then spend is bounded by the session\'s reasoning turns an hour'), # WHO TAKES A GOAL NOBODY HOLDS (E). The owner's word of 2026-12-22 was «off
 # until switched on», so the default is not a word of its own but «as the
 # session says», and a session that says nothing is off. One limit is the
 # lead's: a machine left at `session` follows a policy only as far as
 # CHOOSING among agents already here. Starting one opens a CLI on somebody's
 # subscription, and the host who writes the policy is not that somebody.
 ('orchestration_assign', 'session', _assign, "what this daemon does about a goal nobody holds: session (as the session's policy says, and then at most choosing among agents already here), off, running (choose among them), or start (that too, and a team slot that says launch auto and whose launch profile says unattended_start has its agent started by itself, with nobody at the keyboard and on this machine's account, for a goal that this machine's own side gave it and last worded, ONLY in a session whose every member, there or not, is a participant of this machine's own side: when anybody else joins it is ended at once; one at a time in a session, ended when the goal is done or after an idle hour, four where a program it began still runs; taking the setting back ends none that runs). Off until somebody switches it on: a session whose policy says nothing does nothing, and an off said by either the session or this machine beats any on. No policy ever starts an agent on a machine that did not say start here itself"), # WHAT THE USER CALLS THEIR ORCHESTRATOR (the owner's addition of 2026-12-22).
 # A word of the user's own for one agent, kept in that agent's settings on this
 # machine and NEVER SENT TO THE SESSION: no peer sees it, so none can claim it.
 # Who the orchestrator IS stays decided by `who_speaks`; this only changes what
 # it is called, here. A member who has the name is who is meant by it.
 ('orchestrator_name', '', _orchestrator_name, 'what you call this agent when it is your orchestrator: your other agents on this machine and your own dashboard say it, and --to NAME reaches it here; never sent to the session; empty uses its participant name'),
)

#: WHAT 2.5 SAVED AND NOTHING SETS ANY MORE, and what it did there: `ghostty` opened no window and kept the dashboard in place. Read as the
#: default it would have opened windows in tmux for somebody who had said not to.
READ_AS = {("terminal_backend", "ghostty"): "none"}

def get(name):
    from .config import load_config
    for key, default, parse, _ in SPECS:
        if key == name:
            try:
                value = load_config().get(key, default)
                return parse(READ_AS.get((key, value), value) if isinstance(value, str) else value)
            except (TypeError, ValueError, OverflowError):
                return default.copy() if isinstance(default, (dict, list)) else default
    raise KeyError(name)

def set_value(name, value):
    from .config import load_config, save_config
    parse = next(spec[2] for spec in SPECS if spec[0] == name)
    result = parse(value)
    cfg = load_config()  # a view that keeps its read baseline (R21)
    cfg[name] = result
    save_config(cfg)
    return result

def settings():
    from .config import Setting
    return tuple(Setting(name, about + ' (hot reload)', default, parse,
                         lambda n=name: get(n), lambda value, n=name: set_value(n, value),
                         multiline=parse is _text)
                 for name, default, parse, about in SPECS)
