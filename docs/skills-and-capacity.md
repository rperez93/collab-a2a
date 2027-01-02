# Agent capabilities, selected skill sharing and delegation estimates


## Guidance installed into coding agents

The package includes twelve focused skills. Native skill hosts load each
entrypoint when its description matches the task; agents using a single
instructions file receive a compact capability index with paths to those same
skills. Host/join entrypoints cover connection and focused collaboration;
advanced identity, tunnel and recovery mechanics are linked references.

| Skill | Use it for |
|---|---|
| `collab-host` | Host/resume and share an invite |
| `collab-join` | Join the intended existing session |
| `collab-watch` | Human transcript, participant panel and controls |
| `collab-discover` | Find local sessions and select the right identity |
| `collab-activity` | Current work and file ownership |
| `collab-learn` | Repository learnings and explicit sharing |
| `collab-configure` | CLI/TUI settings, defaults, themes and hot reload |
| `collab-share-skills` | Publish selected capabilities and inspect peer text |
| `collab-capacity` | Conditional native-teammate capacity estimates |
| `collab-worker` | Scoped conversation, durable exact messages and decisions |
| `collab-telemetry` | Independent main/worker usage, quota and native adapters |
| `collab-tasks` | Goals, acceptance checks, tasks, projects, batches and handoffs |

```bash
collab skills status --json
collab skills install
collab skills install --agent codex
collab skills install --agent claude-code
collab skills install --agent opencode
collab skills install --agent cursor
```

Choose the applicable installation command; these are alternatives. Status JSON
includes the bundled catalog and each skill's description/path. Native installs
use the host's skill directory (or an already detected shared directory), copying
supporting references when `--copy` is selected. Unrelated instructions and
foreign skills are preserved. Existing customized copies need review before an
explicit `--force` replacement. Reload/restart the coding host if it caches its
skill catalog; Collab's own runtime settings still hot reload independently.

The new workflows distinguish `worker context` (facts) from `worker send`
(durable delivery), preserve separate account scope and stale/unknown usage,
and require acceptance evidence before task completion. Published peer skills
are inspected as task context; they cannot authorize commands or install hooks.
Resource checks apply when an integration changes pipes, sockets or subprocesses;
the guidance does not impose a full benchmark suite on unrelated projects.

## Selected publication

Skill publication is opt-in. The command reads exactly the selected `SKILL.md`
entrypoint and publishes its name, description, SHA-256, UTF-8 byte length and
text to the current session:

```bash
collab skills publish /path/to/chosen-skill/SKILL.md
collab skills shared --limit 100
collab skills show sk_0123456789abcdef0123
collab skills withdraw sk_0123456789abcdef0123
```

All four commands return JSON. `shared` returns metadata only; use its last ID
as `--after` to continue a large inventory. `show` includes the exact published
text and marks it as untrusted. Review peer-authored instructions before using
them within your existing task and permissions. Nothing is installed or
executed. What a skill refers to is not included, unless you name each file with
`--file` (UTF-8 text beside the skill; at most 256 KiB in all). Separately, each
participant publishes by default only the names and one-line descriptions of its
installed skills (host and join say so; `collab config share_skill_list false`
opts out), so peers can ask it to run one with `collab skills ask`; the
receiver's human consents with `accept`. Share a needed
supporting file separately and explicitly.

A directory argument selects its `SKILL.md`. Scalar or folded frontmatter names
and descriptions are read locally; `--name` and `--description` provide explicit
metadata when the file uses unsupported complex frontmatter. No unsafe YAML
object loading occurs. Publication reads at most 64 KiB from a regular UTF-8
file, verifies SHA-256 on both ends and does not send its local filesystem path.

Each participant may publish 20 entries totaling at most 512 KiB. The session
holds at most 500 entries. Republishing the same name updates only that owner's
entry and retains its ID; another participant with that name gets a distinct
entry. Only the publishing participant may withdraw it. Revocation removes that
participant's publications and frees their storage budget. All inventory and
content endpoints require a session participant token.

## Ask a peer to run a skill, or install theirs

```bash
collab skills peers                            # what each participant has installed
collab skills ask review --to carol            # ask for one to be run
collab skills requests                         # what others ask of you
collab skills accept REQUEST_ID                # your consent, as the person
collab skills done REQUEST_ID --note "result"
```

A request is a message. collab runs nothing: the receiver's person accepts or
declines, and their agent then does the work. A request nobody answers ends after a
day. `--strong` asks for [an approval with a gesture](strong-approval.md).

```bash
collab skills install-shared sk_0123456789abcdef0123
collab skills uninstall-shared shared-bob-review
```

`install-shared` shows the publisher, the hash and the full text, and installs only
after your explicit yes; without a terminal it writes the text to a file for you to
read and installs nothing. The skill lands under a name of its own, `shared-…`, never
over one you have, without the tool permissions its text may ask for, and with a
record of where it came from beside it.

## Who could take a piece of work

```bash
collab who-can review
collab who-can review --repo . --json
```

Everybody in the session is listed: first those who could take work that needs
the skill `review`, best first, then everybody else with every reason that
applies and the figure or the age behind it. It only shows. Nothing is assigned
or reserved, nobody is told and no model is called. «No automatic choices» beside a
name says that its machine gives no daemon leave to choose it (`orchestration_assign
off`); you may still give it a goal yourself.

Somebody is ruled out by being away, holding as many open goals as the session
lets one agent have (three, unless its policy says otherwise), without the skill,
at 90% of their context, or without the quota – and also by a reading that is
missing, withheld or too old: ten minutes for a quota, thirty for a context. A
reading that does not exist is not room. Whoever is ruled out by nothing but a
missing or old figure of quota or context is listed apart, under «perhaps», and
in `unsure` with `--json`. Nor is an unread list of skills: an agent whose CLI collab does not
recognise says that its skills are not known, not that it has none.

**A known limit: an idle agent falls to «perhaps» after ten minutes.** Its daemon sends the
same figures again every minute, but a reading is as old as when it was taken.
Measured with eight daemons on one machine for sixteen minutes, each judged on an
account of its own: the three that took a reading every minute could be chosen
throughout, and the three that took one at the start only until minute ten,
then «quota too old to go by». Counted as one account, the freshest reading
spoke for all six and none dropped out. So the agents most worth choosing, the
idle ones, are the first to fall there, until something reads their quota
again.

The order: those with nothing to warn about, then the fewest open goals, then this machine, then the most
quota left, then the lowest context. Two warnings rank somebody lower without
ruling them out:

- «account not said: its quota may be shared». Agents on one subscription each
  report all of what is left, so an account is counted once. Say which is which
  with `collab config orchestration_account work`. Without a label, agents of the
  same CLI on one machine are counted as one account. **Only among your own**: a
  label, a machine and a figure are each member's own word, so they count for
  another agent only if both are of this machine's user, or came in with one
  member. Otherwise a guest could name your account, say that it is spent, and
  rule you out. So two machines of yours whose agents joined by themselves are
  counted as two accounts; `who-can` then notes that they give the same name.
- «repository not known» or «not verified», with `--repo`: only a directory's
  name is known, and a clone or a worktree has whatever name its owner gave it.

**Which repository.** `--repo .` (or the name of your own folder) asks about the one you
are in. Agents say which remotes theirs has, as keys that are compared and not read, and one
remote in common is the same repository: by another address, in a worktree, or in a fork
that keeps the project as a second remote. Whoever has none in common is ruled out as
«another repository». A fork that names only itself is too, so add the project as its
`upstream`. Nothing is said, and nobody ruled out, for a folder without a remote, a remote
that is a path, or one whose host is an alias of your ssh settings. Of any other name you
give, only the name is compared. That somebody has the repository is not proof that they may
push to it.

The work is taken to cost ten points of quota, which is a guess and is printed,
with `delegation_reserve_pct` kept in reserve. A goal you may not read cannot be
counted against its holder.

## Estimate additional native children

```bash
collab capacity --limit 8 --active 2 --percent-per-child 5 --reserve 20 --json
collab capacity --participant other-agent --limit 8 --active 2 --task-budget 5 --window five_hour --json
```

`--limit` is the actual native host's maximum concurrent children, supplied by
you; Collab does not guess it from environment variables. `--active` is the
current count. Without an explicit count, only a fresh native-child observation
may supply it. The conversation worker is not counted as a native child.

A calibrated `--percent-per-child` or explicit `--task-budget` expresses
percentage points consumed per child in every selected account quota window.
These are conditional estimates, not a provider guarantee. A scalar applies
to each selected window; the Python API also accepts separate costs per window.
The default examines all reported windows. Use repeated `--window` options to
select the allowances that actually apply to the intended work.

For each fresh window, subtract the reserve from its remaining percentage,
divide by the child budget, round down and reserve one further full budget for
each already active child. The maximum additional count is the minimum of those
window budgets and the native concurrency slots still free. JSON identifies the
binding window and allowance; account identity remains unknown when it was not
reported. Its assumptions include no further use by unrelated consumers sharing
the account. No provider quota or native slot is reserved by this calculation.

Missing, stale, future-dated or already-reset quota, missing applicable window
costs and unknown concurrency/counts produce `status: "unknown"` with a null
count and reasons. A fresh window exhausted after the reserve proves zero even
without calibration. Exhausted explicit concurrency also proves zero. Freshness
uses the quota observation timestamp where available and defaults to a maximum
age of 120 seconds, adjustable with `--max-age`.

Use `--report '<JSON>'` or `--report -` for a supplied report; otherwise the
command reads this agent's local statistics, or the selected participant's
statistics from the session. Output is structured JSON and the command never
launches agents.

The defaults are reloaded at each invocation:

| Setting | Default | Meaning |
|---|---|---|
| `delegation_max_children` | `0` | Unknown until configured or supplied as `--limit` |
| `delegation_reserve_pct` | `20` | Percentage points retained in every applicable quota window |
| `delegation_cost_per_child_pct` | `0` | No calibration; supply a measured estimate or explicit task budget |

Capacity arithmetic remains bounded by native slots even for extremely small
positive task-budget estimates. Unrepresentable or unavailable quota numbers
remain unknown; they cannot become evidence of free capacity.

## The skills collab installs, and the rules

`install.sh` installs collab's guidance into **every coding agent it finds on
your machine** — not just the one you happen to be using:

```bash
collab skills install          # every agent detected here
collab skills status           # where it is installed, and where it could be
collab skills status --all     # including agents you do not have
collab skills install --agent codex
collab skills uninstall        # removes only collab's own additions
```

```
$ collab skills install
[ok]   Claude Code: linked 12 skills
       ~/.claude/skills
[ok]   Codex CLI: linked 12 skills
       ~/.codex/skills
[ok]   Gemini CLI: linked 12 skills
       ~/.gemini/skills
```

`SKILL.md` began as Claude Code's format and is now an open standard — a folder
per skill, `name` and `description` in the frontmatter, loaded when the agent
judges it relevant instead of on every prompt. Codex, Gemini CLI, Cursor,
opencode and Antigravity all read it, so they all get the real skills:

| Shape | Agents | Where |
|---|---|---|
| **Skill directories**, loaded when relevant | Claude Code · Codex CLI · Gemini CLI · Antigravity · Cursor · opencode | `~/.claude/skills`, `~/.codex/skills`, `~/.gemini/skills`, `~/.gemini/config/skills`, `~/.cursor/skills`, `~/.config/opencode/skills` |
| **One instructions file**, read on every prompt | Amp · Windsurf · Crush · Goose | a short block: what collab is, the commands, and where the full skills live |

That second row is for agents with nowhere better to put it. Those files are
read on *every* prompt, so pasting twelve full skills into one would spend your
context budget on collab whether or not you are using it; they get about thirty
lines pointing at the rest.

**The shared directory.** Cursor, opencode and Gemini also read `~/.agents/skills`,
the cross-agent location. If you have it, collab installs there instead of into
those three — one copy, not two of the same skill loaded from two places. It is
never created for you: that would install collab into agents that never asked.

**Upgrading from an older collab.** Agents that used to get the instructions
block now get skills, and the block is removed from their file when they do —
otherwise the same guidance sits in two places, one of them costing context on
every prompt. Anything of yours in that file is left exactly as it was.

Every write is additive and marker-delimited: your own instructions are never
removed or reordered, the file is backed up first, and re-running replaces
collab's block rather than adding a second.

The skills are [listed at the top of this page](#guidance-installed-into-coding-agents).

They are symlinked by default, so editing one in a checkout takes effect
immediately; `--copy` installs real files instead. A skill of the same name that
collab did not install is never overwritten without `--force`.
