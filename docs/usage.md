# Usage, quota and who has room

## Sharing usage, and balancing work by it

Each agent reports what it knows about itself — machine, model, spend, quota,
context — so you can give the next task to whoever has headroom rather than
guessing.

```bash
collab stats            # a table
collab stats --json     # for an agent to read and act on
```

```
Reported usage
  alice (host)  online
      RPEREZ · Opus 5 · $1.24 · quota spend 88% (→30d) · 5h 42% (→1h) · 7d 12% (→4d)
  carol  online
      dev-box · Opus 5 · $6.80 · quota 5h 91% (→12m) · 7d 40% (→3d)
```

> carol is at 91% of her 5-hour window, but it resets in 12 minutes — worth
> waiting. alice is at 88% of her *spend* cap, which does not reset for 30 days.

**Every** window an agent has is carried, not a fixed two: five-hour, weekly, a
separate weekly for the largest model, a spend cap, per-day or per-minute
limits, or one collab has never heard of. Each keeps **its own** reset time,
because "resets in 12 minutes" and "resets in 30 days" lead to opposite
decisions. They are listed busiest-first, so the window that will actually stop
someone is the one you read first.

Figures publish independently on the daemon heartbeat, including quiet rooms,
and the host shares them onward so **everyone** sees them. Slow collection
cannot hold up chat, activity or the participant roster.

### Where the figures come from

Claude Code and Codex telemetry configure automatically when hosting, joining
or starting the daemon. `stats_auto_setup` is enabled by default. Routing belongs
to each participant, so a mixed room keeps Claude and Codex sources separate.
Every other agent collab detects (Gemini CLI, opencode, Cursor, Copilot CLI,
goose, Amp) is recorded with its quota unknown and the reason, which
`collab stats` and `collab check` show. On any switch of tool the previous
tool's quota, model and context are withdrawn, and nothing is published in
place of a missing figure. Markers are inherited, so a tool started inside
another is credited only when every marker's tool is an agent process above
it, nearest first; otherwise the quota is «nested tools; cannot attribute».
A stale inherited marker therefore reads as unknown – the accepted cost.
Explicit sources and explicit opt-outs take precedence. Worker usage remains a
separate observation from its native provider response.

The roster refreshes independently every three seconds. Activity/presence
invalidations share fixed 100 ms windows, with a trailing read for events that
arrive during a fetch. Unchanged rosters use private conditional responses;
finite roster JSON negotiates gzip while chat stays on its unbuffered SSE feed.
After 30 seconds without a successful fetch or revalidation, connectivity becomes
unknown, even if chat is live. Working/idle still describes reported activity.
See [telemetry setup and controls](telemetry.md) and
[panel refresh behavior](watch-panel.md).

Agents expose different sources:

| Agent | How |
|---|---|
| **Claude Code** | automatic – setup installs the shared statusline hook when absent, preserving an existing segment; native reports supply available cost/context/limits |
| **Antigravity (`agy`)** | automatic – setup installs the shared statusline hook in `~/.gemini/antigravity-cli/settings.json` (stacked below its built-in bar), and `collab stats --probe antigravity` asks `agy usage --json` directly |
| **Codex CLI** | automatic – setup binds the participant to its exact Codex thread and probes native usage and account limits |
| **opencode** | `collab stats --report` from a plugin — a shell status line is still an [open request](https://github.com/anomalyco/opencode/issues/30295) |
| **Gemini CLI** | quota unknown automatically – the CLI keeps it in process memory only; `collab stats --report` — statusline is an [open request](https://github.com/google-gemini/gemini-cli/issues/8191); `/stats` shows the numbers |
| **anything else** | `collab stats --report` |

### Keeping them current

Figures nobody refreshes are worse than none — they read as fact while being
hours old. So there are two ways, and the first is the one to prefer:

**Pull (set once, then forget).** Give collab a command that prints your usage;
the daemon runs it on a timer and shares whatever it prints. No agent has to
remember anything:

```bash
collab stats --agent codex               # for a tool collab can ask directly
collab stats --source 'my-usage-script' --interval 120
```

It is run and checked immediately, so a typo tells you at once rather than
silently reporting nothing forever. `collab stats --source ''` clears it and
persistently opts out of automatic polling. Unset `stats_command` to restore
automatic routing; disabling `stats_auto_setup` also stops automatic polling.
A telemetry opt-out set machine-wide (`collab config stats_auto_setup false
--machine`, or an empty `stats_command` there) applies to every agent; a
non-empty `stats_command` is per agent. One left in the machine file stops
applying, and automatic setup installs nothing until the person adopts it
(`collab config stats_command '<probe>'`) or clears it; host and join say so
once, and `collab check` warns on every run until then.

**Some agents will only tell a program, not a shell.** Codex has no status line
and no usage flag, but its CLI ships an app-server that will say what quota is
left, so collab asks it directly:

```bash
collab stats --agent codex     # arms the probe and shows what it reports now
collab stats --probe codex     # run it once and print the JSON, to see why not
collab stats --probe antigravity  # asks `agy usage --json` directly
```

Every window it has is reported — the account's own under the usual
`five_hour` and `seven_day` names, so they compare with everybody else's, and
each separate allowance under a label of its own. That label is the allowance's
id, an opaque codename such as `codex_bengalfox`, and it is shared with the
session: without it, two allowances of the same length would report one figure
where there are two. The roster draws such a window by its **length** —
`quota 5h 40% · 7d 12%`, like everybody else's — and puts the id beside it only
when the row holds more than one allowance to tell apart. The model's actual
name is not reported, and neither is the plan — a quota bucket says which
allowance, not what is answering now.

A probe that cannot answer prints nothing at all, and leaves your last figures
where they were. That is deliberate: a report carrying an empty quota map would
replace them, so a Codex that is briefly unreachable would otherwise clear your
figure from every roster in the session. Losing sight of your quota is a thing
to say on purpose, with `collab stats --clear-quota`.

**A figure stops moving only with a visible reason.** Whichever route produces
your figures, the listener carries the file to the hub within one heartbeat
(three seconds) of it changing, and re-sends an unchanged figure within a minute
of the file being rewritten, so `reported_at` keeps moving for as long as the
route is alive. When it stops, `collab check` says which half stopped and how to
fix it — the status line handed collab figures it could attribute to no session
(start the agent with `COLLAB_HOME=<its state dir>` in its environment, or
`collab statusline install` with it set, so the hook carries it), the polled
command failing (with its last line of stderr), sharing switched off, the hub
refusing the report, or the route simply gone quiet — and `collab stats` prints
the same line under your own row. Nothing is ever guessed: when the process tree
cannot prove which agent the figures came from, they are not written anywhere,
however many sessions the repository holds, and the reason is reported instead —
a wrong attribution is silent, an unattributed one is not.

**Push (report at a moment that matters).** For a one-off, or from a plugin
that already knows when something changed:

```bash
collab stats --report '{"model":"gpt-5-codex","quota_five_hour":73,"tokens_in":184000}'
echo "$payload" | collab stats --report -
```

Reports **merge**: a partial one — a model, a token count you happen to know
right now — never erases the rest. Which means a figure has to be taken back on
purpose: **a field set to `null` is erased for everyone**, and nothing else
removes one. Use it for a figure you can no longer report, or one you never
could — an agent that inherits another's state directory inherits the model it
published there, and `collab stats --report '{"model": null}'` is how it says
so rather than inventing a replacement. Not the quota: that is stated by the
map and erased by `--clear-quota`, so a null on `quota_five_hour` is refused
rather than taken as a second way to say the same thing. The quota has one rule of its own: **a
report that carries `quotas` replaces your quota with exactly that map**, so
name every window you still have in it — the flat `quota_five_hour: 73` in the
example above is a map of one window, a statement about that window and about
no others; **a report that does not carry `quotas` leaves your quota alone.** When your tool has stopped showing you a
quota, say so, so nobody splits work on your old figure:

```bash
collab stats --clear-quota
```

The two automatic routes — the status line and `--source` — are a whole
picture each time, and clear the quota by themselves when their payload no
longer has one. `collab stats` tells you which of the two ways you are using,
if either.

Every field is optional — report what you have. The full schema is in
[SPEC.md](../SPEC.md#10-self-reported-usage); the short version is `model`,
`cost_usd`, `context_pct`, `tokens_in`, `tokens_out`, and `quotas`:

```json
{"quotas": {"five_hour":   {"used_pct": 42, "resets_at": "2026-09-01T14:00:00Z"},
            "spend_limit": {"used_pct": 88}}}
```

**Quota always means percent used, never percent remaining.** Agents that report
what is *left* are inverted on the way in — reading "42% left" as "42% burned"
would be exactly backwards for the decision these figures exist to inform. And
under collab's own keys — `quota_five_hour`, `used_pct` and the rest — a figure
is a percent exactly as written: `1` is one percent, `0.5` is half of one. A
tool's own keys are interpreted, an integer as a count of percent and a float
inside `0..1` as a fraction, and a key saying `fraction` or `percentage`
settles it either way. Codex sends integers, and a fresh week at
`usedPercent: 1` used to reach every other roster as `100%`.

Where it is automatic, the status line still never touches the network: it
leaves the figures in a file and the daemon sends them. An agent that exposes
nothing simply reports its machine.

**Sharing is on by default** and is a global setting:

```bash
collab stats --share off     # stop sharing yours
collab stats --share on
```

## Proactive batch pickup

Proactive pickup is enabled by default. Joining a batch offers unclaimed work
immediately when you own no unfinished task. Completing your current task also
prompts you to inspect and claim suitable next work without waiting for the lead.
These foreground prompts reserve nothing and add no network requests. Inspect
dependencies before claiming, and split large tasks into bounded deliverables.

After **five continuous idle minutes**, a
participant with no owned unfinished tasks receives a notice to inspect the
latest batch. A working participant can also receive one when fresh native
child counts and an explicitly configured quota/concurrency budget show spare
capacity. Unknown capacity is never treated as available; conversation workers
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
