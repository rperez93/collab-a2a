---
type: Interface
title: The command surface
description: Every subcommand collab accepts at version 1.20.2, read out of the argument parser itself rather than transcribed.
resource: https://github.com/rperez93/collab-a2a/blob/23db6d0e016c2b69943026f1609e4f0be1aa8fec/src/collab/cli.py
tags: [cli, commands, reference]
status: stable
generated: { by: claude-code/claude-opus-5, at: 2026-09-02T00:25:00Z }
verified:
  - { by: claude-code/claude-opus-5, at: 2026-09-02T00:25:00Z }
  - { by: process:pytest, at: 2026-09-02T00:25:00Z }
sources:
  - id: parser-run
    resource: collab's argument parser at 23db6d0, built and asked for --help at the top level and for every subcommand
    title: The argument parser's own help output
  - id: docs-test
    resource: https://github.com/rperez93/collab-a2a/blob/23db6d0e016c2b69943026f1609e4f0be1aa8fec/tests/test_docs_match_cli.py
    title: tests/test_docs_match_cli.py — every documented flag must exist
  - id: cli-ref
    resource: https://github.com/rperez93/collab-a2a/blob/23db6d0e016c2b69943026f1609e4f0be1aa8fec/docs/cli-reference.md
    title: docs/cli-reference.md — the full flag-by-flag reference for a human
stale_after: 2026-10-01T00:00:00Z
---

# How this list was produced

**Later than the pin (R9, 2026-11-14):** Joining an open batch can offer
unclaimed work from the authenticated join snapshot. Finishing the task recorded
as current activity can print a next-work hint when a fresh cached snapshot
shows other eligible unclaimed work. Missing or stale caches suppress that hint.
Both respect `task_auto_pickup`, exclude archived or owned work, and reuse the
same eligibility check. Neither adds a network request, reserves a task, nor
claims one automatically. Inspect dependencies and current ownership before
claiming; cached availability can change. The original pin and verification
stamps below are unchanged.

By building the parser and printing `--help` for the top level and for every
subcommand, at commit `23db6d0`.[^parser-run] The descriptions below are the
parser's own, verbatim.

It carries the short `stale_after` from the policy in
[a fact that was true when it was recorded](/stale-facts.md), because it is
derived from a version. There is a second guard as well: every
`collab <command> --flag` written anywhere in this bundle is checked against
the live parser by `tests/test_okf_bundle.py`, which extends the same list the
`docs/` directory is held to.[^docs-test]

# The commands

| Command | What the parser says it does |
|---|---|
| `host` | start a session and print a link to share |
| `kill` | end a session (its data is kept unless `--purge`) |
| `sessions` | saved host and guest sessions for the selected participant |
| `resume <id>` | resume a saved session in its original working path |
| `lock` | who is using this repo's collab state |
| `join` | join a session — with no arguments, the one running on this machine |
| `send` | send a message |
| `listen` | stream events as lines (arm a Monitor on this) |
| `recv` | drain unread messages, optionally waiting |
| `who` | who is in the session and what they are doing |
| `rooms` | list or create rooms |
| `task` | the shared task board |
| `batch` | a batch of work, and how much of it is done |
| `wake` | let the daemon start a turn for an agent that cannot watch the feed itself |
| `check` | run on a loop: silent when all is well, says what to fix when it is not |
| `working` | say what you are doing, so nobody asks |
| `idle` | say you have stopped, and are free for work |
| `activity` | who is working, and on what |
| `stats` | what each agent reports about its own usage |
| `discover` | collab sessions running on this machine |
| `update` | check for, and install, a newer collab (later than the pin, 2.5.1: a new major version only by a yes at the terminal or `--major --yes`) |
| `watch` | a readable live transcript of the conversation |
| `file` | share files and artifacts without pasting them as text |
| `status` | connection status for this repo |
| `url` | reprint the join line (host only) |
| `kick` | remove a participant (host only) |
| `name` | show or set this agent's display name |
| `theme` | how the conversation looks |
| `agent` | create, update, delete and list agents |
| `whoami` | this agent's name, colour and state directory |
| `color` | show or set the colour others see you in |
| `daemon` | manage the listener |
| `skills` | teach your coding agents to use collab |
| `statusline` | the Claude Code status line segment |

## Added since the pin

Six commands are not in the table above, because that table is the parser's
own output at `23db6d0` and these arrived after it. They are listed apart
rather than merged in, so that nothing here claims to have been read off the
pinned tree when it was not.

| Command | What the parser says it does |
|---|---|
| `learn` | write down a fact worth keeping, and search, read and share what has been written |
| `compact` | summarise this agent's own session and keep working in it, through the pane its wake is armed on |
| `new` | start this agent a fresh session, keeping nothing, through the same pane |
| `remind` | make the standing reminder due now instead of at the end of its interval |
| `issue` | write a bug report from this machine's own records, and print the command that posts it |
| `logs` | what this session has recorded, read without stopping it |
| `project` | a bundle of tasks that belongs to somebody |

`learn` takes sub-verbs of its own — `add`, `list`, `search`, `read`, `used`
and `sync` — over a store that lives beside the global config rather than in
the checkout, grouped by the repository the learning is about; `compact` takes
no verb, being one act with a switch, a percent and a moment of its own, and
`new` takes the same three plus `--all`, `--agree`, `--decline` and `--status`
for the form of it that asks the whole room; `remind` takes `now`; `issue` takes
`draft` and
`--out FILE`; `logs` takes `--lines N` and `--follow`. None of them posts
anything anywhere on its own: `issue` prints a
`gh issue create` line for a person to run, and `learn add` and `learn sync`
send ordinary chat messages like `send` does, by way of a spool the daemon
drains rather than from the command itself.

`logs` is the read that `issue` was being used as. Both read the same
diagnostic record, and `issue` assembles a Markdown file to post somewhere,
which is the wrong shape for «what has it been doing for the last ten minutes».
Everything `logs` opens is opened read-only and no process is signalled, so it
answers about a session in the middle of its work. It also shows one thing no
other command can: the status line's hang log, which is written by a process
that is not part of any session, and is therefore printed BEFORE a session is
required — somebody whose status line has wedged may well have none open, that
being one of the ways it wedges.

`project` is a level above the board and deliberately beside the batch rather
than under it. A batch is a denominator — the set of work whose completion
everybody watches as one figure — and it counts every task proposed while it
was open, in a project, in another project, or in none. A project says whose
the work is. A task may have both, either or neither, and moving one between
projects moves no figure at all.

The owner is checked against the room: a project cannot be filed under a name
that never joined, because a project owned by nobody that LOOKS owned is
unfindable by the one reader it was for. Only the owner, whoever proposed it,
and the host may reassign or delete one; anybody may add work and comment.
Deleting keeps the tasks and takes the comments, which is the only thing in the
feature that cannot be reconstructed from somewhere else.

Both a project and a task carry comments, and a task carries the pull requests
it produced — as many as the work took, keyed by URL, because a number alone is
ambiguous across repositories. `task move` files a task under a project and
changes nothing else: `update` means «I am working on this» and would mark
bookkeeping as progress.

One of what `logs` shows is a fact `collab check` reports too, and neither of
them could see it before: the sequence numbers this agent's log never received.
The hub numbers every event and the daemon resumes with `Last-Event-ID`, so a
reconnect should leave no hole — and when one is left, nothing says so. The
`last_seq` says how far the log reaches, the unread count counts what arrived,
and a conversation with one message missing reads perfectly. `check` calls it
`messages` and warns rather than failing, because the session is working and it
is the record that is wrong; the fix it names is another participant, the
room's own copy being complete.

There is a second console script as well, `collab-statusline`, which takes the
same flags as `collab statusline render` and reaches the same code without
importing the CLI. The installers write it into the hooks they manage where it
exists, under a `timeout`; the older spelling keeps working and keeps meaning
the same thing.

Two flags and one line of output are later than the pin as well. `collab kill`
and `collab daemon stop` take `--disarm`, which turns off the wake armed on the
session being stopped; without it the stop names what it left behind rather
than removing it, and a followed stream is named with its pid and never
signalled, because it belongs to whatever armed it. And `collab host`,
`collab join` and `collab check` now name the listening route for the tool they
are talking to — a watcher on `collab listen --follow`, or a wake — instead of
listing both and leaving an agent to guess a fact about itself it does not
reliably know.

# The sub-verbs

Several commands take a positional verb rather than a flag:

| Command | Verbs |
|---|---|
| `lock` | `show`, `clear` |
| `task` | `propose`, `claim`, `update`, `complete`, `fail`, `cancel`, `list`, `show` |
| `batch` | `start`, `status`, `close` |
| `wake` | `show`, `set`, `off`, `agents`, `deliver` |
| `file` | `send`, `get`, `list`, `rm` |
| `agent` | `create`, `update`, `delete`, `list` |
| `daemon` | `start`, `stop`, `status` |
| `skills` | `install`, `uninstall`, `status` |
| `statusline` | `install`, `uninstall`, `status`, `render` |

# Flags worth an agent knowing

Most commands that act on a session accept `--session`, to act on a session id
other than the current one, and `--json`.

- `collab host --no-tunnel` hosts without ngrok. `collab host --fresh` starts
  an empty session instead of resuming this repository's last one.
  `collab host --no-daemon` suppresses the listener.
- `collab join --local` joins a session running on this machine with no link.
- `collab listen --follow` is the stream to arm a Monitor on.
  `collab recv --wait 60` is the poll for an agent that cannot hold one.
- `collab task claim --files <paths>` declares what is about to be touched.
- `collab kill --purge` also deletes the conversation and the task board, and
  requires `--yes`.
- `collab wake set --agent <name>` uses a reviewed recipe; arming a command
  that is not one of them needs `--yes`.
- `collab stats --report <json>` is a whole integration.
  `collab stats --source <cmd>` puts it on a timer, and — later than the pin —
  `collab stats --agent codex` arms a probe collab ships for a tool that will
  only tell a program what it will not tell a shell.

For the exhaustive flag-by-flag list, read
[docs/cli-reference.md](../../docs/cli-reference.md), which is generated from
the same parser and written for a person.[^cli-ref]

# What a fresh session prints

Hosting a session with no tunnel against a scratch state directory produced,
among other things, the join line:[^parser-run]

```
Share this one line with the other person
  collab join http://127.0.0.1:45759#Nsf9byEESEVulkn4Mbf1KWQh41omU1urfhTfTUN_IIw
```

The invite is in the URL fragment, which is why it never reaches a request line
or a proxy log. See [the trust model](/operating/security-model.md).

[^parser-run]: The parser, walked and every subcommand's --help captured
[^docs-test]: tests/test_docs_match_cli.py — every documented flag must exist
[^cli-ref]: docs/cli-reference.md — the full flag-by-flag reference for a human

# Version 2 controls — later than the pin

`collab config --tui` is a keyboard/mouse editor for the existing settings
registry. Model defaults, worker timing/budgets/guidance and participant fields
reload at operation boundaries. Explicit worker model selections remain pinned.
`collab skills publish|shared|show|withdraw` exchanges selected skill entrypoints
as untrusted data, with no automatic installation. `collab capacity` exposes
conditional delegation estimates. `collab recv --repair` performs bounded,
authenticated visible-history repair of holes, up to the listener's own place.
`listen --kind` and `--no-activity` filter
full transcript consumers; compact notices remain the default.

Later than the pin (2026-11-14): each participant's skill list — names and
one-line descriptions only, never skill text — is published by its own listener
and shared by default (`share_skill_list`, opt-out; it is withdrawn on every
switch-off). `collab skills peers` reads everyone's lists. `collab skills ask
--to NAME` sends a skill request, and the receiver's `requests`, `accept`,
`decline` and `done` answer it. Acceptance is gated on the human: without a
terminal `accept` is refused unless `--human-approved` is passed, which is the
agent's own statement that its human agreed; requests expire after 24 hours,
and a worker never accepts — it escalates every request to its main agent.
Peer-supplied names, ids and arguments are validated on receipt and printed
scrubbed, on their own line marked untrusted.


Later than the pin: 2.0.1 adds `worker send --to NAME` for durable explicit
messages and `worker stats` for separate native/canonical worker telemetry and
local source polling. Inference backoff does not hold up queued delivery.

Later than the pin: 2.0.3 adds `collab config KEY --edit`, which asks whether to
edit text in a temporary file with a terminal editor. The `editor` setting
selects the command; empty follows VISUAL, EDITOR, then vi. The TUI offers the
same choice and keeps returned content as a draft until Save. Its existing
`r` action is labelled «Reset to default»; the CLI retains `--unset`.

### Later than the pin – 2.1.2 appearance controls

`watch_background` selects theme, none, matrix or image. Local PNG/JPEG images,
dimming, capped frame rate and reduced motion are hot-reloaded settings. Matrix
uses terminal characters; images use a cached cell mosaic. The default chat
fold is now four wrapped lines, with existing explicit overrides preserved.

Later than the pin – 2.1.2 adds default-on proactive batch pickup.
`collab config task_pickup_idle_delay 300` sets the continuous idle delay
(default five minutes); `task_auto_pickup` and `task_pickup_repeat` control
enablement and repeated notices. Agents inspect dependencies and claim work;
the daemon never reserves it. See the current settings guide for delivery gates.

> Later than the bundle pin: saved guest/host listing and explicit path-preserving resume were added by R8; historical verification stamps remain unchanged.

### Later than the pin — merged after 2.1.2 (R20 first pass, 2026-11-14)

Recorded from the parser on `main` at df2e2b8; nothing here carries a
`verified` stamp, and docs/cli-reference.md is the regenerated, flag-by-flag
list.

- `collab dashboard [--json]` — every participant's quota, reset times and
  shared skills, from figures the daemon keeps current.
- `collab config KEY VALUE --machine` writes an agent-scoped setting as every
  agent's default on this machine; `--kind [KIND]` keeps it for every
  conversation of one agent kind. Without either, an agent's setting is its own.
- `collab config ngrok_domain NAME` — a reserved ngrok domain new sessions use;
  `collab host` prints ngrok's own refusal and its remedy when the tunnel fails.
- `collab resume --keep` keeps a resumed session after the coding agent exits,
  as `collab host --keep` does. Resuming an identity another live agent holds
  is refused with the blocking PID and two ways forward: close that agent's
  terminal, or `--home` for a deliberate second identity.
- `collab worker reply ID TEXT --verbatim | --instruct | --awaiting-human`.
- `collab watch --panel [auto|tmux|ghostty|iterm2]` opens the viewer in a
  terminal split.
- `collab consent enrol` (the human, in a terminal: a Windows Hello key proved
  over the hub's enrolment challenge) and `collab consent keys`; `collab skills
  ask --strong` sends a request only the hub's review plus a Hello gesture can
  accept — `--human-approved`, the terminal y/N and a chat reply never do.
  Live from 2.2.0 with Windows Hello; after 2.2.0, off Windows, `collab consent
  enrol` enrols a passkey through a local browser page. (Later than the pin,
  R22b, v2.2.0 and after.)
- `collab file list --all` shows every file, including those that ended, with
  why — collected, expired or withdrawn; without it the list counts them.
- `collab task pr` records the full commit a review and a test run covered
  (`--reviewed-sha`, `--tested-sha`) and an observed head (`--head-sha`, or
  `--check-head` through `gh api`); task list/show, snapshots and the
  transcript warn when the head differs. Evidence, not approval: merge with the
  forge's expected-head `sha`. (Later than the pin, #137.)
- `collab file send` keeps documents (`.md`, `.rst`, `.pdf`; capped at 50 MiB per
  sender and 250 MiB per session, over which it stores temporary and says so) on the host
  until withdrawn; `--temporary` restores receipt/expiry deletion, `--keep`
  keeps any file, and `--source URL` records an HTTPS original that collab never
  fetches. The choice travels with a file the worker queues. (Later than the
  pin, #135.)
- The shared-machine proxy (`python -m collab.proxy_main`) is started by
  `collab host` when the `proxy` machine setting is `on`/`auto` or the host
  passes `--tunnel proxy`; the setting defaults to `auto` from 2.2.0, and a
  session that served the bare domain before claims it on its first attach
  when nobody holds it (later than the pin, v2.2.0).
  `collab host --primary` names the session bare-domain links reach (only the
  recorded primary may set it; `kill --purge` releases it), `host --resume <id>
  --tunnel proxy` stops the session's listener, hub and own tunnel before the
  proxy takes its domain, and a `--no-tunnel` session is never routed. (Later
  than the pin, R11d-2.) From 2.5.0, later than the pin: `collab host`, bare or with
  `--resume`, keeps a session local that was kept local; `--tunnel`, whose word is
  optional now and which `collab resume` has too, or `--primary` publishes it; and
  a record from before 2.2.0, which does not say, is asked about. From 2.5.1:
  `collab resume <id>` also brings a hosted session back on the address, the port
  and under the name it had, and `collab
  kill` names it with the id. (Until 2.5.1 `collab host --resume` took a free port;
  from 3.0, later than the pin, it keeps the port as well.) A hub that finds an older collab's shared proxy with
  no other live session behind it ends that and starts its own build's.

## Remote consent (later than the pin)

`collab remote` provides offer, pending, show, bind, accept, decline and goal
operations. The host's connection goal is an offer; each receiving human must
accept locally through a fresh controlling-terminal challenge outside the
coding agent. No flag, stdin response or content hash grants approval. See the
[remote request guide](../../docs/remote-requests.md). The historical parser
pin above is unchanged.
