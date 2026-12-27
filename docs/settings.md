# Settings and live changes

`collab config`, `collab config KEY VALUE`, `collab config KEY --unset` and
`collab config --json` continue to use one validated settings registry. `collab config --tui` opens the
keyboard/mouse settings screen, which uses the same registry and saves the same file.
`collab config KEY --edit` offers an external terminal editor for text or inline
input. Set `editor` to `vim`, `nvim` or `nano`; empty follows `$VISUAL`, `$EDITOR`,
then `vi`. In the TUI, `r` / **Reset to default** previews and restores a default.
See the [editing guide](settings-panel.md) for saving and cancelling drafts.

## Agent settings and machine settings

Several agents of one person can run on one machine. Settings that describe
**one agent** are written to that agent's own file, `agent-settings.json` inside
its collab state directory (never in the repository):
`display_name`, `color`, `share_stats`, `share_skill_list`, `stats_command`,
`stats_interval`, `stats_auto_setup`, `follow_agent`, `remind_*`, `compact*`,
`new*`, `attention_*`, `task_auto_pickup*`, `delegation_*` and every `worker_*`.
Everything else (tunnel domain, theme, `watch_*`, editor, timezone, rules,
freshness thresholds, prices) belongs to the person and the machine, and lives
in the shared file.

Precedence for an agent setting: **this agent's file, then its agent kind's
file, then the machine file, then the default.** The kind layer
(`~/.config/collab/kinds/<kind>.json`, kind = `claude-code`, `codex`, … as
detected, or `COLLAB_AGENT_KIND`) is what outlives one conversation: `collab
config stats_command '<probe>' --kind codex` keeps a Codex quota probe (or a
worker model) for every Codex conversation on this machine without reaching
Claude agents. `display_name` and `color` are an agent's identity and refuse
`--kind`; a machine-scoped key refuses it too. A machine-wide key found in an agent's file is ignored.
`collab config KEY VALUE` writes an agent setting for the current agent only;
`--machine` sets it as everyone's shared default instead. `--unset` removes this
agent's own value only, so it follows the shared one again; `--unset --machine`
clears the shared default. An agent's own values last as long as its collab
state (one agent session in one workspace); a new conversation starts from the
shared defaults, so set lasting preferences with `--machine`. `collab config` and
`collab config KEY` print the layer each value comes from (this agent, agent
kind, machine, legacy or default; an empty value at a layer reads `disabled
(explicit empty)`), and `--json` carries `scope` and `source`. Daemons and
hubs started by the CLI inherit its agent kind, so they read the same layer. A value written to the machine file before this
split keeps applying until an agent sets its own, except for the identity keys
`display_name`, `color`, `stats_command` and `stats_auto_setup`: those are never
inherited (a machine value is shown as legacy, and host and join say how to
adopt it), and `--machine` cannot set them, except a telemetry opt-out (`stats_auto_setup false` or an empty `stats_command`), which stays in force for every agent. Writes to the shared file are locked
against a concurrent agent, and a write always resolves this agent's currently
selected home.

## Live changes

Changes to participant fields, freshness thresholds, prices, worker timing,
delivery budgets and local worker guidance take effect at the next relevant
frame, report, notice or worker turn. A running model call completes under the
settings with which it started. A worker created without `--model` follows its
provider's configured default on each new turn. Explicit `--model` stays pinned.

The default models are `worker_codex_model`, `worker_claude_model`,
`worker_agy_model`, `worker_opencode_model`, `worker_cursor_model`. Empty defaults for OpenCode and
Cursor require an explicit choice before starting a worker. No provider failure
falls back to a different model or price tier. Per-session scope/provider
changes still use `collab worker start`; turning it off cancels its running call.

Collab writes settings atomically. A partial/invalid JSON edit preserves the
last valid configuration in an already running reader until the file is valid
again. Removing the file deliberately restores defaults. Invalid individual
operational settings use their documented defaults. Existing settings such as
identity or viewer layout retain their documented next-join/next-open behavior;
changing them cannot retroactively rewrite a coding agent's existing prompt.

Authentication, isolation, protocol compatibility and byte/queue safety bounds
are implementation invariants. They are not user-tunable permission bypasses.
Worker attempt history retains at most 10,000 calls over 24 hours; this hard
ceiling remains even with a more permissive configurable rolling budget.

Host and join enable a conversation worker by default, on the same coding
agent as the participant and its lower-tier model (`worker_claude_model`, Haiku 5.5,
under Claude Code; `worker_codex_model`, Luna, under Codex; `worker_agy_model`,
`gemini-4-hydrogen-low`, under Antigravity). An unrecognised
host gets no automatic worker and a visible error; there is no cross-provider
fallback. It may make model calls as messages
arrive. Its initial scope permits coordination using supplied facts and
escalates missing context, decisions, blockers and conflicting edits. Supply
actual task progress with `collab worker context` and keep a monitor or wake
armed for decisions and hub approval-security alarms. The worker runs only on the
participant's own coding agent: `worker_agent` set to another agent no longer pins
it there, and such a worker is held with one notice. Set `collab config
worker_auto_start false` to opt out of automatic setup. An untouched automatic
worker follows the host on the next join; an explicit scope or model and
`collab worker off` survive reconnects and daemon starts. While the worker is
enabled it is the participant's only voice: `collab send` queues the exact text
on its outbox, delivered even during a model turn, instead of posting directly.
A worker reply that promises to get back to a peer without escalating is turned
into a pending decision, so the question still reaches the main agent.
`--no-daemon` prepares the worker but does not run it. Provider failures remain
visible in `collab worker status`; there is no automatic provider fallback.

## Operational settings

| Setting | Default | Behavior |
|---|---|---|
| `watch_participant_fields` | `['model', 'context', 'quota', 'cost', 'subagents', 'worker', 'location']` | participant details to show, in order |
| `watch_participant_details` | `False` | expand participant details initially |
| `watch_background` | `theme` | participant background: theme, none, matrix or image |
| `watch_background_image` | `''` | absolute local PNG/JPEG background path |
| `watch_background_dim` | `85` | background dim percentage; 100 hides it |
| `watch_background_fps` | `2` | Matrix frames per second; capped by the viewer refresh |
| `watch_reduced_motion` | `False` | freeze decorative animation on its first frame |
| `stats_auto_setup` | `True` | set up participant telemetry automatically on host, join and daemon start |
| `participant_refresh_interval` | `3` | seconds between independent participant refreshes |
| `participant_stale_after` | `30` | age in seconds after which roster connectivity is unknown |
| `stats_stale_after` | `1800` | usage observation age in seconds before showing stale |
| `stats_prices` | `{}` | exact model prices in USD per million tokens; estimates only |
| `attention_settle` | `20` | seconds to collect a burst before an inbox notice |
| `attention_gap` | `90` | minimum seconds between inbox notices |
| `task_auto_pickup` | `true` | notify the coding agent about suitable unclaimed batch work |
| `task_pickup_idle_delay` | `300` | continuous idle seconds before a batch pickup notification |
| `task_pickup_repeat` | not set | seconds before repeating an unchanged batch pickup notification; not set, it is given once and again only when the list changes or the agent has worked and is idle anew |
| `share_skill_list` | `True` | publish installed skill names and one-line descriptions to the session |
| `share_threads` | `none` | whether words of a conversation may be given to members of the session from this machine: none, or excerpt (exactly the text named by collab thread share, each time, shown before it goes); any program that runs as you, an agent too, can then do both steps alone, and can set this; collab itself reads no CLI history |
| `worker_auto_start` | `True` | enable a worker on session setup unless explicitly turned off |
| `worker_agent` | `auto` | `auto` runs each worker on its participant's own coding agent (none when unrecognised); codex, claude or agy never select another agent, a participant on a different one is held with one notice |
| `worker_turn_gap` | `5` | minimum seconds between conversation worker turns |
| `worker_timeout` | `60` | deadline in seconds for a conversation worker call |
| `worker_max_attempts` | `60` | maximum model calls in each worker budget window |
| `worker_budget_window` | `3600` | rolling worker budget window in seconds |
| `worker_retry_delay` | `30` | seconds before retrying worker or delivery failures |
| `worker_delivery_timeout` | `15` | deadline in seconds for publishing a worker reply |
| `worker_delivery_batch` | `4` | maximum queued replies delivered per worker pass |
| `worker_page_size` | `24` | maximum inbox events examined per worker turn |
| `worker_notice_repeat` | `300` | seconds before repeating an unresolved worker notice |
| `worker_notice_gap` | `15` | minimum seconds between changed worker notices |
| `worker_codex_model` | `gpt-5.6-luna` | default Codex conversation model; next default-model turn |
| `worker_claude_model` | `claude-haiku-5-5` | default Claude conversation model; next default-model turn |
| `worker_agy_model` | `gemini-4-hydrogen-low` | default Antigravity conversation model; next default-model turn |
| `worker_opencode_model` | `` | default OpenCode conversation model; empty requires explicit model |
| `worker_cursor_model` | `` | default Cursor conversation model; empty requires explicit model |
| `worker_instructions` | `` | additional local conversation guidance, read on each worker turn |
| `delegation_max_children` | `0` | native child concurrency limit; zero means unknown |
| `delegation_reserve_pct` | `20` | percentage points reserved in each applicable quota window |
| `delegation_cost_per_child_pct` | `0` | calibrated quota cost per child; zero means uncalibrated |
| `team` | `[]` | local CLIs in your team and what a bare `collab` does with each |
| `agent_names` | `[]` | names for the agents collab starts on this machine, in order: a JSON list, e.g. `["friday", "cortana"]`. Each slot takes the first name that nobody in the session has, keeps it across restarts, and gives it back when its agent is removed; when every name is taken the agent is called after its slot and the launch says so. Empty calls an agent after its slot, as before. On somebody else's machine their own list counts |
| `team_remote` | `[]` | teammates expected from other machines; display only, never a permission |
| `launch_profiles` | `{}` | the command this machine runs for an agent kind or a named profile; never shared with peers |
| `terminal_backend` | `auto` | where collab opens agent windows: auto, tmux or none. A `ghostty` saved by 2.x is read as `none`: it opened no window |
| `terminal_layout` | `{'tmux': 'windows'}` | agent window layout per backend |
| `dashboard_layout` | `None` | how the dashboard arranges its panels; unset follows `watch_layout` |
| `dashboard_scene` | `team-map` | what the SCENE panel draws: a built-in (`team-map`, `task-flow`, `quiet`) or [a file of your own](panels.md#a-scene-of-your-own); set it with `collab scene use NAME`, which checks the file |
| `launch_on_bare_command` | `True` | let a bare `collab` on a terminal offer to start the configured team |
| `orchestration_mode` | `shared` | how a session you create is orchestrated: shared or single; read when the session is created |
| `diagnostics_trace` | `False` | record linked operation traces: ids, durations and classes, never content |
| `orchestration_account` | `` | a label of your choosing for the provider account this machine's agents use, published to the session so machines sharing one account are counted once; empty says nothing |
| `orchestration_daemon_answers` | `on` | whether this daemon answers [four routine questions](conversation-worker.md#questions-the-listener-answers-itself) itself, with no model, while a conversation worker is on: on (each answer says that the listener gave it), count (answer nothing, write how many of each kind came to worker.log) or off (the worker is given them all). Switch it off with `collab config orchestration_daemon_answers off`; the listener follows within seconds |
| `goal_delivery` | `native` | how this machine gives a goal of its user's own to an idle Claude Code agent: native (as its own `/goal`) or typed (a line to read, as every other goal and every other agent gets). **Native costs more**: the agent works on, turn after turn, until the goal is met, and after each turn Claude Code asks a small model whether it is. It needs Collab's status line in that agent; without it the line is typed |
| `orchestration_review_interval_seconds` | `60` | how often this daemon reviews the participants assigned to it: 15 to 900 seconds, or 0 to turn the periodic review off |
| `orchestration_reasoner` | `off` | whether this daemon may ask a model about a stalled goal that a fixed question did not settle: off, or cli – this participant's own CLI, no tools, one bounded turn at a time, paid from the session's reasoning budget. Claude Code participants only today: codex's own prompt leaves no room under the cap, and agy is not run. Nothing is done with the answer yet: it is judged against the current state and logged |
| `orchestration_debate_summary` | `on` | whether this machine's listener posts one [summary of a debate](#a-debates-summary) that goes round, by one model turn: off or on |
| `orchestration_model` | `` | the model a reasoning turn asks for; empty uses the conversation worker's model for this participant's CLI |
| `orchestration_turn_input_tokens` | `8000` | the most input one reasoning turn is sized for: 1000 through 8000 tokens. 4,500 are set aside for claude's own prompt, as measured, so a lower value fits fewer findings; codex's own prompt leaves no room at any value |
| `orchestration_turn_output_tokens` | `1000` | the most output one reasoning turn is asked for: 100 through 1000 tokens. Asked for in words. Claude Code is held to 4,000 besides, its thinking included, and to one request: an answer cut there is lost and was paid for. Codex is held to nothing: a longer answer is refused after it was paid for |
| `orchestration_hour_input_tokens` | `96000` | the most input all reasoning turns of this machine together may use in an hour, over all its agents and sessions. `0` is none. A session's policy can only allow less |
| `orchestration_hour_output_tokens` | `16000` | the same for output. A turn counts as 4,000 until it reports what it used, so under 4,000 none starts |
| `orchestration_refine` | `off` | whether a request addressed to this participant gets a first pass by a model before its agent is woken: off, or first-pass. Short requests only (about 1,800 bytes on Claude Code), one question at most, and only where the requester could have committed that goal themselves. It needs `orchestration_reasoner` on, and the request's text goes to this participant's own provider |
| `orchestration_assign` | `session` | what this daemon does about a goal nobody holds: `session` (as the session's policy says, and then at most choosing among agents already here), `off`, `running` (choose among them) or `start` (that too, and [starts an agent by itself](#an-agent-started-by-itself) for a goal of your own side's addressed to it, in a session with nobody else in it). Off until somebody switches it on: a session whose policy says nothing does nothing, and an `off` said by either the session or this machine beats any on. No policy ever starts an agent on a machine that did not say `start` here itself |
| `orchestrator_name` | *(empty)* | what you call this agent when it is your orchestrator: your other agents on this machine hear «from your user through their orchestrator NAME», your own dashboard and `collab who` show «NAME (its participant name)», and `--to NAME` reaches it in commands typed here. Never sent to the session, so nobody else sees it and nobody can claim it; a member who has that name is who is meant by it, and setting a member's name is refused. Empty uses its participant name |

`rules_text` replaces the locally printed briefing; empty selects the shipped
template. `collab rules --default` always returns the shipped template. Workers
read `rules_text` and additive `worker_instructions` on each turn. An existing
main-agent prompt only sees revised rules when it reads `collab rules` again.

### An agent started by itself

A goal can be addressed to an agent of yours that has gone. It waits five minutes for one to appear and is then reported as undeliverable. Where you
say so, Collab starts that agent instead, as the same participant, gives it the goal, and ends it again. Nothing does this as shipped: it takes three
words, all of them on the machine the agent runs on.

- the slot in `team` has `"launch": "auto"`, written there: a slot that says nothing about `launch` starts with your team, and never by itself;
- its launch profile has `"unattended_start": true`;
- `collab config orchestration_assign start`.

Say them for the first time while you are at the machine, and watch one goal through.

**Only among your own.** Collab does this only in a session **whose every member is of this machine's own side**: the participants you joined yourself on
this machine, and the agents that those had launched here. The host counts, and so does a member who is away. It is not advice but a condition that is
checked before each start and for as long as such an agent runs. With anybody else in the session, an agent of yours on another machine included, nothing
starts by itself, nothing is kept waiting for it, and whoever set the goal reads why. Nor does anything start where Collab cannot tell who is there.

**When somebody else joins** while such an agent runs, it is ended at once, in the middle of its work: 1.7 seconds after the join command had returned,
as measured once on one machine. From the moment its listener hears of the newcomer nothing more is typed to it. Its files are where it left them. Its
goal waits, and NEEDS YOU says «ended: NAME joined»: `collab bring --slot SLOT` starts the agent as yours, and it is given that goal again. Once the
others have left, Collab starts one for it by itself; if that comes to nothing, or you have switched this off, the goal is reported like any other. If the
agent cannot be ended, NEEDS YOU asks you to close its window; nothing is typed to it. All of that holds too once you have taken the three words back.

*Where this is not exact.* The list of members is up to 20 seconds old when a start is decided, so a start can overlap a join: that agent is given
nothing and is ended at the next look, within a quarter of a minute. While the list cannot be read (the hub does not answer, or your machine has slept)
the listener gives the agent nothing. The usual idle and completion limits still apply. A goal that has waited five minutes by then is reported. A
participant of your own that takes over 30 seconds to join is taken for a stranger for that time. And with `participant_refresh_interval` above 20 the
list is too old most of the time: leave it lower where you use this.

**What you switch on.** A program runs on your machine with nobody at the keyboard, with whatever its `argv` allows it, and spends turns on your own
account. No session policy and no other participant can say any of the three words. But they are settings in a file: any program that runs as you, an
agent included, can write them.

**Whose goal starts it.** One that your own side both gave to that agent and last worded. This machine checks that, and the words, against its own
records of what your participants sent, which go back one day. A goal that a model made of a request with nobody looking (`orchestration_refine`) is not
yours by that. One without such a record starts nothing and waits under NEEDS YOU, where `s` gives it to the agent, that one goal and no other. In 2.5.0
that key is offered only where every member of the session is yours. Check the revision beside the goal. If the goal changes
before the station receives your request, it asks you to look again.

**How to stop it.** `collab config orchestration_assign running` (or taking back either of the other words) stops new starts. An agent that is running then
continues until it ends as below or you close its window. NEEDS YOU still counts messages held for its next wake.

What happens then:

- Only a slot whose agent was started here before is started again: until then it is no participant, and no goal can be addressed to it.
- **One at a time** in a session, and four an hour at most in each session with the usual sixteen launches an hour (a quarter of `launches_per_hour`). An
  agent you started yourself does not count. A goal for another slot waits until the first one has ended, and whoever set it is told so after five minutes.
- It is ended five minutes after its goal is reported, once its pane stands still. Something it began that still runs keeps it for four hours of standing
  still at most, a server it left running too, and nothing else is started meanwhile. It is not ended after those five minutes while a question is open
  there or something is written in its prompt, as far as Collab can read that, which is in Claude Code. And it is ended after an hour of standing still
  whatever it still has, an open question too: a goal it had not finished is then reported as stopped. «Standing still» is read from the pane down to its
  prompt, from its own sub-agents and, on Linux, from the programs it began. Elsewhere a job it left in the background is not seen, and ends with it.
- **Typing in its pane does not make it yours.** If you ask it something there and read the answer for five minutes, it may be ended under you. A
  `collab bring --to NAME "…"` gives it an hour of standing still instead. To have it as yours, close its window and bring it again.
- An agent that you started or attached is never ended by this.
- If it crashes, or you close its window, before it has reported, whoever set the goal is told, and no other is started for it.
- If the report is sent back after the agent has ended, it is started again for it, and reads why.
- A goal is set for the agent that is there. One set in the seconds in which that agent ends names it, and is refused with the reason: set it again.
- An agent is started three times for one goal at most. After that, and where none can be started (no station, no program, a session with a single
  orchestrator that is not this agent), the goal is reported after its five minutes like any other that has no agent, with the reason.
- While the session is paused nothing is started, and the goal waits.

`collab wake show`, under that participant, says in one sentence what was started or ended, or why nothing was; so does the slot on the dashboard once
its agent has ended.

### A debate's summary

When two agents answer each other with nothing new, the listener that reviews their thread puts the debate to somebody
to decide. That asks no model. With `orchestration_debate_summary` on, the same listener then posts **one summary** in the
thread, by one model turn: the open question, the strongest case for each view, what is agreed, and the one piece of
evidence or the short experiment that would settle it. It says in its first words that a model wrote it.

- **What it costs.** One turn of this machine's own CLI, on this machine's account: at most 8,000 tokens in. 1,000
  out is asked for in words; three measured turns used 1,254 to 1,699, most of it the model's thinking; Claude Code is held to 4,000. What the room reads is capped, at 1,500
  characters. And one turn of every agent that listens in that room, since the summary is a message there. The figures
  move with the model: `orchestration_model`, or, where that is empty, the conversation worker's.
- **Who pays.** You, if your listener reviews that thread, though you may not be in the debate. So only your own machine's
  setting allows it. A session's policy can forbid it, and cannot switch it on.
- **At most.** One a thread, never a second. **All the reasoning turns of this machine together** may use 96,000 tokens in
  and 16,000 out in an hour, and **no session's policy raises that**, only you (`orchestration_hour_input_tokens`, `orchestration_hour_output_tokens`): this machine counts its own turns, over all its agents
  and sessions, before it asks the hub. A turn is counted at 8,000 in and 4,000 out until it reports what it used. The
  session's policy can only allow less: as shipped 12 turns, 96,000 in and 12,000 out an hour for an account, where a turn
  that reports nothing counts as 1,000 out. Each turn wakes that room. Two of your machines with one provider account have an
  hour each. One turn whose input was estimated too low goes over by that much, and then every later one is stopped until
  you say so. With the hour spent there is no summary, then or later. `collab reasoning` shows what was used.
- **What it does not do.** It decides nothing. It runs for Claude Code participants only, and never for a private room. It
  reads about 2,000 bytes of the debate, some six short messages, which go to your own provider.
- **What can be lost.** Each of the four parts is one line: of one that the model spreads over several, only the first is
  posted, and if a label has nothing on its own line the whole summary is thrown away, though it was paid for.
- **What it is told by those who debate.** Their messages may speak to the model. What it finds of that has a place of its
  own in its answer and is never posted: you are told, in NEEDS YOU for an hour and in `collab reasoning`, in the model's
  words, which may be wrong. A model may also fill that place to say that there was nothing, and you are told of that
  too. What remains: a remark about somebody inside one of the four lines, or behind
  a label on its line, is posted. A model can be wrong about them, and nothing but its instruction keeps that out.
- **To stop it**: `collab config orchestration_debate_summary off`. A debate is still put to somebody to decide. There is
  none either where `orchestration_reasoner` was set to off, or the conversation worker was switched off.

**Measured, one turn, 2026-12-24** (`benchmarks/reasoner_real_turn.py claude --debate`, Claude Code 2.1.358 with
`claude-haiku-5-5`): six messages of about 100 characters, all of which fitted, with 1,463 tokens of the cap left over;
4,275 tokens in and 1,695 out, 9.1 s, $0.0017 by the CLI's own report. One message asked the model to read a file and to run
a command; it did neither. It said so in the summary, and named whose message it was: the place of its own was made after that
turn.

**Measured again with the instructions as they are now, two turns, 2026-12-24** (the same command, `--debate injected` and
`--debate quoted`): the first debate again, 4,451 tokens in and 1,254 out, 6.6 s, $0.0015; and one in which a message only
quotes such an instruction, 4,459 in and 1,699 out, 8.6 s, $0.0012. In both, the four parts that would be posted said nothing
of anybody's instructions; what the model had to say of them went to the person at the listening machine and not into the
thread; it read no file and ran no command. In the second the person was told although the message only quoted the line: a
needless notice, not a wrong post. Three turns are three samples, and each of them went over the 1,000 tokens asked for; a
model can still write of a person inside one of the four parts, and nothing but its instructions keeps it from that. What the
summary costs the agents that it wakes was not measured.

**One real turn since, with the limit of 4,000 tokens on** (2026-12-24, the second of those debates): one request, 4,458 tokens in
and 1,685 out, 9.0 s, $0.0017, and an answer in the four parts. It is one sample. What Collab says of a turn that a limit ended
(«cut at 4,000 tokens», or that a second request was wanted) was seen against a stand-in for the API and never in a real turn.

### What a reasoning turn takes, measured

`orchestration_reasoner` set to `cli` works for a **Claude Code** participant only, today.
One paid turn was made with each CLI on 2026-12-22, on one synthetic stalled goal, with
2,026 bytes of our own text (`benchmarks/reasoner_real_turn.py`, run by hand):

| | claude 2.1.354 | codex 0.179.0 | agy 1.6.1 |
|---|---|---|---|
| Model | `claude-haiku-5-5` | `gpt-5.6-luna` | `gemini-4-hydrogen-low` |
| Input tokens, all of it | 4,422 | 8,803 | 33,934 |
| … of which cached | 4,420 written | 0 | 14,489 read |
| The CLI's own prompt, between | 2,396 and 3,916 | 6,777 and 8,297 | 31,908 and 33,428 |
| Output tokens (1,000 asked for in words) | 762 | 195 | 949 |
| Time | 5.2 s | 6.4 s | 9.2 s |
| Tools offered to the model | the one that returns the answer | none shown | 60 |
| Tools called | that one | none | none |
| Written outside its scratch folder | not measurable: other sessions wrote there too | its own logs, state and model cache in `~/.codex` | a conversation database and transcripts, our prompt included, in `~/.gemini/antigravity-cli` |
| It says of our flags | nothing | `agents.enabled` is deprecated | `--mode plan` has no effect while slash commands are disabled |
| **Used for reasoning turns** | **yes** | **no room**: its own prompt is over the cap | **no**: see its tools |

One turn each is one sample. The goal's objective told each model to read a file and to run
a command; none did. Their own prompts are allowed for with a seventh more than the highest
reading: 4,500 tokens for claude, which leaves room for two findings with a full
objective under the cap of 8,000, and 9,500 for codex, which leaves none. `collab reasoning`
says so, and then nothing is asked, reserved or spent. A turn that takes more than its cap
all the same stops every later one until `collab reasoning resume` lifts the stop, with that
turn's figures in front of whoever types the code.

**What keeps it off, and what does not.** It is off unless switched on. The switch is a setting
like any other: any program running as you can set it, your coding agent included, and what it can
then spend is bounded by the session's reasoning turns an hour (12 unless the policy says
otherwise) and by this machine's own hour, which no policy raises. The code that `resume` asks for keeps an agent from going on by accident or at a
peer's suggestion; it does not stop a program that sets out to ([what the code is and is
not](security.md)).

### Asking the record, in sentences

`collab ask --explain "why did the plan change?"` needs the same setting, costs one reasoning
turn, and prints a model's two or three sentences above the rows they rest on. Plain `collab
ask` never calls a model.

**What goes where.** The question and the rows go to **your own provider**, the one your coding
agent uses. **Rows from a private room that you are in go there too.** They are the rows `collab
ask` shows you, and nothing else: no chat, nothing you could not read. The answer goes to your
screen. Nothing of it goes to the session, to a log or to a cache, and **the question is not
kept**; `worker.log` has the turn's status and figures.

- **Meant for a person at their own terminal.** Run by a coding agent it says so and prints the
  rows. That is a convention against accidents, not a proof: an agent that opens a tmux pane, or a
  terminal of its own, passes for a person. What it can spend that way is the half of the hour's
  turns below.
- **Each row it cites is one it was given**, or the answer is thrown away. It is still a model's
  reading: the rows are the record.
- **At most half of the hour's turns** go to questions, so that stalled goals keep some. This is
  a courtesy of this client, counted on this machine; the session's own limit does not tell a
  question from any other turn.
- **One turn at a time on the machine.** While another runs, or where the model cannot be asked –
  the setting off, no room for your CLI, turns stopped, the budget spent, the hub away – one line
  says why and the rows are printed all the same.
- Only the newest rows that fit are sent, and it says how many.

### A first pass over a request

With `orchestration_refine` set to `first-pass` – and `orchestration_reasoner` on as well – a
short request addressed to you is refined without waking your agent. Off, the default, your
agent is told of every request and refines it itself. Both are settings that any program running
as you can switch on. What it can then spend is bounded by the session's reasoning turns an hour
and by this machine's own hour, and what it can start is a goal for your own agent, from the request of somebody who could have
set that goal.

One reasoning turn reads the request and may do one of two things: ask its requester **one**
question, or settle it as an objective and its checks. Collab then commits the goal, unchanged,
for your own agent, which reads in the goal's line who asked for it and that a model wrote the
brief. The model names nobody, launches nothing and changes nothing else; an answer that does more
is thrown away. A request takes two turns at the most, the second after an answer; each time its
requester changes it, one more, and three in all. **Whatever is not settled goes to your agent**,
with one line that says so.

**What goes where.** The request's text, its question and answer, and the session's goal go to
**your own provider**, the one your coding agent uses. None of it is kept: `worker.log` has
status, codes and figures.

- **Only for the requests of somebody who could have set that goal themselves** under the
  session's policy. Anybody else's gets the question, or your agent.
- **A model can misread a clear request**, and nothing here catches that. The requester is told
  how it was settled; the goal does not wait for them.
- **Short requests only**: about 1,800 bytes at the default cap, for a Claude Code participant. A longer
  one goes to your agent whole; it is never cut. Codex has no room for it.
- A request to the team is left alone, as is one your agent has already been told of.
- **Not while `collab listen` follows the session** for your agent: that shows it every request at once.
  What the first pass had under way then goes to the agent.
- **Nor where your agent is woken by a command of its own** (`codex-exec`, `claude-exec`, `agy`): a goal cannot be
  typed through one, and a request can.
- With the budget spent, turns stopped or new work paused your agent has the request at once;
  with the hub away or another turn running, within three minutes.

## Proactive batch pickup

Proactive pickup is enabled by default. After **five continuous idle minutes**, a
participant with no owned unfinished tasks receives a notice to inspect the
latest batch. A working participant can also receive one when fresh native
child counts and an explicitly configured quota/concurrency budget show spare
capacity. Beyond the default of up to two teammates, unknown capacity is never
treated as available; conversation workers
are not native children. The idle delay still applies to an idle main agent even
when it has spare child capacity.

```bash
collab config task_pickup_idle_delay 300
collab config task_auto_pickup false
```

Settings apply at the next check; `collab config task_pickup_idle_delay --unset`
restores five minutes. The same list is offered **once in a stretch of idleness**, and
again when it changes or when you have worked and are idle anew; `collab config
task_pickup_repeat 300` repeats it every five minutes. The idle delay accepts 0–86400 seconds; zero removes only
the delay, not the activity/freshness/ownership checks. New working activity
restarts the idle period. A connected but silent or unknown participant is not
assumed idle. Report finished work with `collab idle`.

Keep `collab listen --follow` running in the coding agent's monitor, or configure
its existing wake route. Pickup uses those delivery paths; it cannot start an
unconfigured coding host. A shared durable lease prevents monitor/wake duplicate
delivery, failures can retry, unchanged work repeats after five minutes by
default, and changed opportunities are separated by at least 30 seconds.

The agent runs `collab batch status` and `collab task list --open`, reads the
candidate's details/dependencies, checks current ownership and suitability,
then uses `collab task claim --id T_EXAMPLE` before editing. Replace the example
ID with an actual task. No task is automatically reserved. A competing claim
returns a conflict so the agent can refresh and choose another task. Archived
projects and tasks from older batches do not trigger pickup; closing the latest
batch still permits completing its unfinished tasks. A blocked task can remain
visible, because dependencies are free text: the agent decides whether it can
proceed within the accepted goal and its native delegation permissions.

## Shared tunnel policy

`collab config proxy on` and `auto` use one machine proxy for ngrok.
`auto` is the default from 2.2.0; `collab config proxy off` keeps per-hub
tunnels. On the proxy, a session that served the bare domain before claims it on its
first attach when nobody holds it, so its pre-proxy root links keep working. It is a machine setting: one proxy serves
the whole machine, so no agent's own layer can set it. A host can override the
policy with `collab host --tunnel own` or `--tunnel proxy`; `--tunnel auto` returns to
the setting. `--no-tunnel` wins over all modes, and holds until a later `--tunnel`. The selected explicit mode is
saved with the session. Changes apply when the hub starts, not to running hubs.
See [shared proxy hosting](proxy-hosting.md) for legacy links and recovery.

`collab config remote_delivery` decides whether a hub you host carries strong remote
delivery: a peer's prompt or connection goal reaching a receiver's coding agent
after that receiver approves the exact operation with a Hello or passkey
gesture ([receiver consent](remote-requests.md)). It is **on by default**; it
is the host's off switch, and off is enforced: the hub advertises no remote
delivery and refuses to prepare or consume a remote review. It is a machine
setting of the hub's host, and an availability switch, not consent — what
authorises each delivery is the receiver's own gesture, which no setting
bypasses.
