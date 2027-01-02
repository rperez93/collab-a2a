# Participant telemetry

Open a participant in `collab watch` with Enter/Space or a click. Model,
context, quota, cost, coding subagents and the conversation worker have separate
rows. Missing is unknown, including the difference between zero children and
an unavailable child count. `observed_at` records when a source observed a
figure; reposting the worker's state does not freshen the main agent's usage.

Documentation screenshots use synthetic main and worker measurements.
[Reproduce the captures](screenshots.md).

## Sources and integration

Host, join and daemon startup configure telemetry by default for the detected
Claude Code, Antigravity (`agy`) or Codex participant (`stats_auto_setup true`).
Claude Code and Antigravity install their shared statusline hook when absent,
preserving any existing user segment (Antigravity sets `stack_with_default: true`
when creating a new hook so its built-in bar stays visible).
The hook resolves the calling participant – it never pins the last joiner's
identity into global settings. Codex binds its automatic probe to that
participant's exact thread. Mixed Claude/Antigravity/Codex rooms keep separate routes.
The first Claude or Antigravity observation arrives when its host next invokes the hook
(and `collab stats --probe antigravity` asks `agy usage --json` directly);
Codex probes immediately and then at `stats_interval` (120 seconds by default).
Every other agent collab detects (Gemini CLI, opencode, Cursor, Copilot CLI,
goose, Amp) is recorded with its quota unknown and the reason, which
`collab stats` and `collab check` show. On any switch of tool the previous
tool's quota, model and context are withdrawn, and nothing is published in
place of a missing figure. Markers are inherited, so a tool started inside
another is credited only when every marker's tool is an agent process above
it, nearest first; otherwise the quota is «nested tools; cannot attribute».
A stale inherited marker therefore reads as unknown – the accepted cost.
The main agent's model travels by the same route and at the same cadence as
its quota: Claude Code's and Antigravity's status line `model.display_name` on every render, and
for Codex the last `turn_context.model` in the thread's own rollout tail (else
thread/read), so a `/model` switch shows after the next turn and probe. Other
agents show `m:?` – unknown, never guessed.
The hub derives `main_model`, `worker_model` and `model_changed_at` beside
`model_observed_at` on every report; null is unknown. The first sighting is not
a change, a disabled worker has no model in use, and posted copies of these
fields are overwritten.

Explicit `stats_command` settings override automatic routing. Clearing with
`collab stats --source ''` is a persistent opt-out; `collab config --unset
stats_command` restores automatic routing for a configured participant.
`collab config stats_auto_setup false` disables automatic sources and future
hook setup; it does not uninstall a hook already in Claude's settings.
A telemetry opt-out set machine-wide (`collab config stats_auto_setup false
--machine`, or an empty `stats_command` there) applies to every agent; a
non-empty `stats_command` is per agent. One left in the machine file stops
applying, and automatic setup installs nothing until the person adopts it
(`collab config stats_command '<probe>'`) or clears it; host and join say so
once, and `collab check` warns on every run until then.
`share_stats off` stops main and worker publication. Existing explicit adapters
and manual reports remain available.

No transcript-directory scan or account credential collection is needed.
Native reports can still be supplied with `collab stats --provider PROVIDER
--report -`. Select the correct Collab identity with `COLLAB_HOME` or its stable
agent-session environment. These payload adapters do not start coding agents.
Automatic collection only reports what the host exposes; absent metrics remain
unknown. Inspect `collab stats`, `collab status --json` and `collab check` for
source errors and stale participant refreshes. A source error is about the
command configured now: clearing or replacing the command takes it away.

Roster refresh, activity publication, main collection, worker collection and
stats publication run independently with one outstanding operation per route.
A slow usage command no longer delays the daemon heartbeat or conversation.
Participant refresh defaults to three seconds; presence and activity events
share a fixed 100 ms refresh window without making chat wait for HTTP. Events
arriving during a read trigger one trailing read. A private ETag permits an
unchanged roster to return an empty 304 response, which renews its fetch age. New clients negotiate bounded authoritative batch
pace headers on 304 responses, so elapsed time and ETA remain current. A
missing or malformed clock observation forces a full read on the next refresh.
Older hubs without ETags continue returning complete rosters. Finite roster
responses negotiate gzip; SSE chat and file streams are not buffered for it.
A roster older than `participant_stale_after` (30 seconds) becomes unknown even
if the chat connection is still live. Working/idle is the last reported
activity, distinct from [connectivity](concepts.md#online-not-heard-from-offline). No reported activity means
unknown, not idle.

| Agent | Quota detected automatically | Supported source (adapter or report) | What remains unknown |
|---|---|---|---|
| Codex | yes – app-server probe, verified against codex-cli 0.169.0 | App-server `thread/tokenUsage/updated` payload; account limits via existing `collab stats --agent codex`; complete filtered `thread/list` children supplied by a local adapter | Another app-server cannot prove the active status of children in the original server; no guessed price |
| Claude Code | yes – statusline hook | Main statusline JSON for cost/context/limits; explicit subagent-statusline task snapshot for visible agent-task counts | Visible tasks are not a lifetime count; statusline context counters are not session token spend |
| Antigravity (`agy`) | yes – statusline hook (and `collab stats --agent antigravity` via `agy usage --json`, verified against `agy` 1.5.27) | Main statusline JSON for model, context, cost (`cost.total_usd`), quota (`quota.*.remaining_fraction`, inverted) and visible `subagents`; `agy usage --json` for all quota buckets | Visible subagents are not a lifetime count; `cost.total_usd` may be estimated (`estimated: true`) |
| OpenCode | no – not verified; quota unknown | Local server/SDK session messages plus children and status snapshots | Pagination without completeness flags cannot establish session totals; context/quotas need an explicit source |
| Cursor | no – not verified; quota unknown | SDK `getUsage()` aggregate usage and settled `cost.chargedCents` | CLI result text is not an SDK usage report; configured subagents do not establish running counts; unsupported context/quotas stay unknown |
| Gemini CLI | no – gemini-cli 0.32.1 fetches its quota with its own credentials and keeps it in process memory; no file, subcommand or shell variable exposes it | `collab stats --report` | Quota, cost and context; its shell exports only `GEMINI_CLI=1`, so a command cannot name its session |

For Codex the optional adapter wrapper is `{ "params": <notification params>,
"children": [...], "children_complete": true }`. Only use a complete,
parent-filtered child list. For OpenCode use `{ "messages": [...],
"messages_complete": true, "children": [...], "children_complete": true,
"statuses": {...} }`. Message IDs deduplicate snapshot rows. Completeness is a
promise by your adapter, not inferred from an empty page. Cursor consumes the
aggregate once; it does not add `runs` again. Claude's subagent statusline is
opt-in; preserve any existing user hook and return its required row format.

Use `collab stats --report` to supply additional canonical observations from a
trusted local integration: `subagents: {active, total, source, observed_at}`,
`context_tokens`, `context_limit`, `source`, `observed_at`. Never publish
conversation contents, access tokens, or account identifiers in telemetry.

## Costs, quota and workers

Reported cost is preferred. Estimates require exact-model rates configured in
`stats_prices`: USD per million `input`, `output`, and optionally `cached_input`
and `cache_write` tokens. Canonical input excludes separately counted cached
input. If a necessary cache rate is absent, no estimate is produced. There are
no embedded price guesses. Reported charges may be zero for included usage;
that is distinct from missing billing data.

Account quota percentages describe allowance windows. They are not money or
per-agent token budgets, and must not be summed across participants sharing an
account. Context is one model window; it cannot be added across children.

The conversation worker publishes two counts. `attempts` is how often its model was called, a call that failed included: the
panel's «model calls», and what its hourly budget counts. `turns` is how many steps it has made through its inbox, also those that called no
model because nothing in them was for it to answer: the panel's «inbox steps». It also publishes its
pending decisions, health and available provider-envelope usage. It is not a
coding subagent. Known positive pending counts are visible beneath collapsed participant
headings. Only an explicit worker status `reported_at` dates that alert;
missing status time stays unknown even if token or cost observations are new.
Codex/Claude/Antigravity/OpenCode worker envelopes can provide tokens; Claude/OpenCode may
provide cost. Cursor CLI and custom adapters leave usage
unknown unless separately instrumented. Recorded worker cost covers observed
provider usage; a failed call can consume unreported usage. It is not a billing
ledger. Overall `share_stats off` suppresses publishing both kinds of usage.

## Primary references (checked 2026-09-19)

- [Codex app-server](https://developers.openai.com/codex/app-server): thread usage notifications, filtered child threads, account allowance windows.
- [Claude statuslines](https://code.claude.com/docs/en/statusline): main context/cost/limits and subagent task payloads.
- [Antigravity CLI statusline and usage](https://antigravity.google/docs/cli/statusline): `settings.json` `statusLine` payload and `agy usage --json`.
- [OpenCode server](https://opencode.ai/docs/server/): session children, status and messages.
- [Cursor TypeScript SDK](https://cursor.com/docs/sdk/typescript): aggregate `getUsage()` and billed charges.

Model, context, cost and token groups also retain independent observation times.
A child-only snapshot cannot refresh the main agent's figures, and a cost-only
update cannot refresh context or quota. Partial reports merge locally as well as
on the hub; explicit null removes a figure. Nullable cache counts mean unknown,
so they cannot be used to produce a price estimate.

## Worker reports and sources (2.0.1)

Main usage still uses `collab stats`; worker observations have their own durable
store and publication path. The worker provider can differ from the coding host.
Use any supported native adapter, or canonical JSON from a trusted local tool:

```sh
collab worker stats --report '{"quotas":{"five_hour":{"used_pct":35}},"quota_scope":"independent","source":"local worker adapter"}'
collab worker stats --provider claude --report -
collab worker stats --source '/absolute/path/to/worker-usage' --interval 120
collab worker stats --source ''
collab worker stats --json
```

`--provider` accepts `codex`, `claude`, `antigravity`, `opencode`, `cursor` and `canonical`.
It selects a payload adapter, not a model or account. A source may use native
hooks, a local SDK, or `collab stats --probe codex` when that probe addresses the
worker's account. Collab cannot discover private provider data the tool does not
expose. Missing quotas/context remain unknown; do not fabricate them.

Quota scope is `shared_account`, `independent`, or `unknown`. Only explicit local
knowledge can establish the relationship to the coding agent's allowance. The
source payload may carry this field; `--quota-scope` overrides it when configured.
Do not add shared allowances together. A worker model-call budget is a local
spending guard, not provider quota.

Worker reports and worker sources are **partial observations**: omitted groups
retain their previous timestamps, becoming stale normally; `quotas: {}` clears
worker allowances. Explicit null masks a measurement without resurrecting a
native aggregate beneath it. Main `stats --source` retains its existing whole
picture quota behavior. Explicit worker snapshots override observed native
aggregate values; describe their accounting period with `cost_scope` and source.
Neither path refreshes the main agent's quota. `share_stats off` stops publication
and cancels a worker source in flight; previously shared figures retain their
historical timestamps on peers.

A worker source runs asynchronously in its configured working directory. Changes
reload on the next heartbeat and cancel the previous command. Output is bounded
at 256 KiB, with a 20-second deadline and process-group cleanup. Source errors
are visible locally through `worker stats`, without copying command output into
peer telemetry. Sources are explicit local commands, never accepted from peers.

Observed native usage now retains cache-write tokens and original model labels.
Mixed-model lifetime totals are marked as such; bounded model buckets are visible
in `worker status`. Complete usage envelopes from failed calls are counted;
missing or interrupted usage remains unknown. Provider-reported cost is not
necessarily billed cost: Claude reports an estimate at list prices, while Cursor
SDK `cost.chargedCents` is a settled charge. No model-proposed usage is trusted.

## Process and machine resources

The [resource collector](resources.md) publishes bounded CPU, resident memory
and IO observations separately from token usage and account quotas. Missing or
stale measurements remain unknown. It honors the same stats-sharing switch.
