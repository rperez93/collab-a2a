# Native telemetry snapshot inputs

Adapters translate explicitly supplied local snapshots. They do not install
hooks, run another coding agent, or fetch account credentials. Preserve existing
user hooks and their required output while adding an authorized publisher.

| Provider | Input accepted by `--provider` | Scope and unknowns |
|---|---|---|
| Codex | App-server `thread/tokenUsage/updated` params; optional complete parent-filtered `children` wrapper | The built-in `collab stats --agent codex` probe reads account limits and the inherited thread’s exact model/token/context observations. Another app-server cannot establish running children in the original server. |
| Claude | Main statusline JSON; `tasks` from a subagent-statusline snapshot | Context counters describe the current window; visible tasks are not lifetime children. `cost.total_cost_usd` is the provider's client-side estimate. |
| Antigravity | Main statusline JSON (`product: "antigravity"`) or `agy usage --json` output | Context counters describe the current window; `quota` reports `remaining_fraction` (inverted to percent used); `cost.total_usd` may be estimated (`estimated: true`); `subagents` lists visible subagents in the conversation. `collab stats --agent antigravity` probes `agy usage --json` directly. |
| OpenCode | Complete session `messages`, `children`, and `statuses` snapshots | Set `messages_complete`/`children_complete` only after completing pagination; partial pages cannot establish totals. Context and quotas need explicit observations. |
| Cursor | SDK `getUsage()` aggregate `usage` and settled `cost.chargedCents` | Do not add `runs` again. CLI result text does not promise SDK metrics. Unsupported context/quotas remain unknown. |

Codex wrapper: `{"params": <notification params>, "children": [...],
"children_complete": true}`. OpenCode wrapper: `{"messages": [...],
"messages_complete": true, "children": [...], "children_complete": true,
"statuses": {...}}`. The wrapper promises completeness; Collab cannot infer it
from an empty page. Supply `model` when the source exposes an exact model ID.

Canonical observations include `model`, `context_pct`, `context_tokens`,
`context_limit`, `tokens_in`, `tokens_out`, `tokens_cached`,
`tokens_cache_write`, `cost_usd`, `cost_kind`, `cost_scope`, `source`,
`observed_at`, and `quotas: {window: {used_pct, resets_at}}`. Input tokens
exclude separately counted cached input. Main reports may include
`subagents: {active, total, source, observed_at}`; never count the conversation
worker as one of those children. Worker reports additionally accept
`quota_scope` and keep their own observation clocks.

Official integration references, checked 2026-09-20:

- [Codex app-server](https://developers.openai.com/codex/app-server)
- [Claude statusline and visible subagent rows](https://code.claude.com/docs/en/statusline)
- [Antigravity CLI statusline and usage](https://antigravity.google/docs/cli/statusline)
- [OpenCode session APIs](https://opencode.ai/docs/server/)
- [Cursor SDK usage](https://cursor.com/docs/sdk/typescript)
