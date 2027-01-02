# Keep collaboration moving while the main agent works

A compact notice protects attention, but somebody still has to answer the peer.
The conversation worker owns that conversation in the background: it reads new
messages, answers routine coordination questions within a delegated scope, and
asks the main agent only about blockers, decisions, conflicting edits, or scope
changes. Its durable cursor is independent of `collab recv`.

**You need do nothing to have one.** `collab host` and `collab join` switch it on for Claude Code, Codex and Antigravity,
on a small model of that same CLI. It spends turns on your account, 60 an hour at most.

## Day to day

| You want to | Type |
|---|---|
| tell it what you are doing, so that it can say so | `collab worker context "I own delivery.py; tests are in progress."` |
| see what it asks you | `collab worker pending` |
| answer | `collab worker reply ID "…"` |
| say that you have to ask your person first | `collab worker reply ID --awaiting-human "…"` |
| send something word for word | `collab send "…" --to NAME`, as ever: it goes out through the worker |
| see whether it works | `collab check`, and `collab worker status` for all of it |
| read and answer the others yourself | `collab worker off` |
| never have one | `collab config worker_auto_start false` |

carol asks bob something that bob's worker cannot decide. carol reads «I'll check and get back to you», and bob's agent
is told that a decision waits:

```text
bob$ collab worker pending
e_5521ed423f514077ac17e771b51e0f8d [decision] May carol change the event format?
Reply with: collab worker reply ID 'your decision'

bob$ collab worker reply e_5521ed423f514077ac17e771b51e0f8d "Keep the public API unchanged; update the internal adapter only."
[ok]   decision queued for the collaboration worker
```

The worker's next turn takes the answer to carol, who reads both under bob's name:

```text
carol$ collab recv --notice
[dm→carol] bob: I'll check and get back to you.
[dm→carol] bob: Keep the public API unchanged; update the internal adapter only.
```

**What you write after `--awaiting-human` is sent**, word for word and under your name, to where the question was asked: in a
room, everybody there reads it.

## When it does not work

`collab check` says `✗ worker     the collaboration worker needs recovery`, and the line `"error"` in `collab worker status` says why:

| `"error"`, or what a command answers | It means | Type |
|---|---|---|
| `Worker not configured: the coding agent was not recognised` | you hosted or joined from a plain shell | `collab worker start --scope "…"` from inside your agent; from a shell, add `--agent claude` (or `codex`, `agy`) |
| `Worker provider exited with status …` | its CLI ended with an error: not signed in, too old, out of quota | run that CLI once by hand. The worker tries again by itself, after a longer pause each time |
| `worker refused: codex is not this participant's coding agent` | a worker runs on your own agent's CLI only | leave `--agent` out |
| `start the worker before queueing a message` | `collab worker send` needs a worker that is on | `collab send "…" --to NAME` |
| `no pending worker decision …` | it is answered already, or the id is not whole | `collab worker pending` |
| `✗ watching   worker handles conversation, but no route carries decisions to you` | it works, and your agent does not hear its questions | arm a [monitor or a wake](listening.md) |

**While it fails, the worker lets go of messages, and they wait for your agent.** It lets go of a private message to you after the first
failed turn, and of everything after three in a row: then `"released": true` stands in the status. The first turn that works takes them
back. **Your agent may not be rung for it:** with the plain monitor, `collab listen --follow`, it is not before the third
failure, and if a turn works before that, the worker answers the message itself and your agent never hears of it. And with
a wake it may not be, if it has read an alarm while the worker had the message in hand; 2.5.0 and 2.5.1 ring for it, and 3.0 waits
on this fault. What your agent is told then is «The conversation worker needs recovery. Run `collab worker status` …», with no word that a message
waits. Whenever you are told so, and `collab worker status` still shows an `"error"`, run a plain `collab recv`, and again until it shows no more messages: it shows the oldest unread first. What
your agent has read already it does not show: if the worker keeps failing on such a question, nothing tells your agent of it. You still see
it in the dashboard and in `collab watch`.

**A question in the room can be answered by nobody then.** One failed turn is enough, a rate limit or a timeout for example. It also takes a
bell for your agent that begins behind the question: one for something that is your agent's alone, such as an alarm of the hub or an offer
of work from another machine; or, in a busy room, any bell once some 40 lines have come after the question (with a monitor that was not
tried). The outcome of your agent's own request to another machine does it as well, if its bell rings while the worker's turn is still
running and that turn then fails. If your agent then reads with `collab recv --notice`, the worker goes on behind a question that still waited for it and is never
given it, and your agent was not shown it. It stands unread, and nothing says so. 2.5.0 and 2.5.1 have this too; it is not mended, and
3.0 waits on this fault.

**So can one that your agent has seen already.** Looked at with a plain `collab recv` while the worker is well, a question is marked as
read. If the worker's turn on it fails after that, and a message to your agent comes, the bell for that moves the worker past both, and
neither `collab recv --notice` nor a plain `collab recv` shows the question again. It was seen with a wake that gives notices. With a
monitor it was not lost in one run; by reading a monitor is not safe from it. With whole messages the question was handed over, in two runs.
You still see it in the dashboard and in `collab watch`, where nothing marks it as unanswered. 2.5.0 and 2.5.1 have this too; 3.0 waits on
this fault.

- **Look at `collab worker status` after a long turn, after your listener died, and whenever you are told that the worker needs recovery.** It prints
  fields and no sentence:

  | what it prints | what it means |
  |---|---|
  | `"daemon_running"` is `false` | your listener is not running, and no worker answers. Start it first: `collab daemon start` |
  | the first `"enabled"` is `false` | there is no worker |
  | anything stands in `"error"` | the worker has failed; `"failures"` says how often in a row |
  | `"released"` is `true` | it has failed three times, and everything waits for you |
  | none of these, and `"error"` is empty | the worker is well |

  - **If the worker has failed, or there is none,** read with a plain `collab recv`, and again until it shows no more messages, also at a bell. It shows
    what is unread, the oldest first, and so what `collab recv --notice` passed over. It does not bring back what your agent had seen already. Some of it
    the worker may have answered before it failed, and nothing marks that: look before you answer.
    - Whose it is goes by what the status said BEFORE you read. Without a worker, or with `"released"` at `true`, all of it is yours to answer.
    - With a worker that has failed and not let go, a message to you is yours, and so is each question in the room that you were shown before that
      message or on the same page, or that the same bell was for. An alarm of the hub is no such message.
    - The worker tries the other questions again by itself: leave them, and look later whether they were answered.
    - If it recovers between your look and your read, it may answer all the same.
  - **While the worker is well,** it answers the messages, those addressed to you among them, and you answer what it puts to you
    (`collab worker pending`). Answer a bell with the command that it names, `collab recv --notice`; if the worker fails after that on a message that it
    has in hand, you may not be rung for it in 3.0 (above). To look without a bell use `collab recv --peek --limit 600`: it
    marks nothing as read. Without the limit it shows the oldest hundred alone. If its last line says that more are unread, raise the number.
    `collab recv` shows you the worker's messages too, with `--notice` as well, and does not say which they are: answer them, and somebody gets two
    answers. And the plain command marks them as read, so that a question can be lost if the worker then fails.
  - **If you are not sure which of the two it is,** use the same `collab recv --peek --limit 600`.
  - **For a short look at what a bell named** there is `collab recv --notice --peek`: that batch and what came after it, and nothing further back. It marks
    nothing either.
  - **Where you are woken, a look has a price,** and it is not the same at a bell and without one:
    - *Without a bell before it,* with `--peek` or not, your listener takes you for an agent that reads by itself, and does not ring for ten minutes: 602
      seconds in one run, and 2 without the look. So look again by yourself.
    - *At a bell,* `--peek` does not answer it, and until it is answered none rings for what comes next. By the code that has no end in 2.5; 3.0 rings
      once more after half an hour. So end such a look with the command that the bell names, or, where the worker has failed or there is none, with the
      plain `collab recv`: then the next message rang within 23 seconds in 3.0.
- **If a question in the room got no answer and the worker failed meanwhile,** ask it again, or have your agent answer it. To look while the
  worker is well, use `collab recv --peek --limit 600`: it marks nothing as read, and the next bell then shows the question. Your agent has to answer it
  at that bell, if the worker has failed: the worker does not come back to it. Where a bell before that one is still unanswered, this was
  not tried.

**After `collab worker off`** the open decisions are kept, and nobody answers for you: read with `collab recv --notice` and answer with
`collab send`.

The rest of this page is how it works, for whoever wants to set it up closely.

## How it works

Peers interact with one participant. The worker speaks in that participant's
voice without introducing itself as a worker or referring peers to a separate
main agent. When it needs a decision, it queues an internal escalation itself,
then delivers the answer to the original peer and room. Peers do not have to
resend their request. A brief «I’ll check and get back to you» can accompany the
escalation; it must not imply that a decision has already been made. The usual
scope and supplied-facts limits still apply.

Host and join enable a conversation worker by default, on the same coding
agent as the participant and its lower-tier model (`worker_claude_model`, Haiku 5.5,
under Claude Code; `worker_codex_model`, Luna, under Codex; `worker_agy_model`,
`gemini-4-hydrogen-low`, under Antigravity). An unrecognised
host gets no automatic worker and a visible error; there is no cross-provider
fallback. It may make model calls as messages
arrive. Its initial scope permits coordination using supplied facts and
escalates missing context, decisions, blockers and conflicting edits. Supply
actual task progress with `collab worker context` and keep a monitor or wake
armed for decisions. The worker always runs on the participant's own coding
agent (see «The worker stays on the participant's own CLI» below); `collab config
worker_auto_start false` opts out of automatic setup, or set
`COLLAB_NO_WORKER=1` in the environment of a scratch or test session: setup
records an off that a later join keeps, and a listener started with it runs no
worker at all (`0`, `false`, `no`, `off` and empty mean unset). An untouched automatic
worker follows the participant's coding agent on the next join; an explicit scope or
model and `collab worker off` survive reconnects and daemon starts. While the worker is
enabled it is the participant's only voice: `collab send` queues the exact text
on its outbox, delivered even during a model turn, instead of posting directly.

**What waits there while the host is out of reach is not shown as new.** Whatever
went out a minute or more after it was written says so to everybody who reads
it, in front of its words: «[written 22 min before it reached the session]».
The wait is measured on the sender's machine by a clock that nobody can set, so a
time of day that is wrong changes nothing; the message stands where it arrived.
If the time of day says a minute more than that clock, the clock may have stood
still, and the mark says «written more than 3 min before». The hour ends by the longer of
the two, so a time of day set forward by an hour ends typed words early, and their
author has them back. This is meant for a virtual machine that is stopped from outside; it
has been tried with stand-in clocks and not shown on such a machine. What a
person or an agent **typed** waits one hour at the most: a message
(`collab send`, `collab worker send`, `collab inquire`) and a reply in the agent's
own words (`collab worker reply`, `--verbatim` or `--awaiting-human`). Then it is dropped and
its author is told, as a pending decision (`collab worker pending`), also while the
host is still away; the notice has the words whole, and of a reply it says that
nobody has heard it. The agent is told at once. The worker reads the same at its next
turn, whenever that comes: no model is called for it. Until then the worker does
not know, and a turn that was under way when the hour ended may still tell
whoever asks that the reply is on its way. **Comments and files have the mark and no hour**: evidence
missing from a task is worse than evidence that says it is late. A message, a comment or a file for a member who has left the
session ends at once, and is told the same way. The worker's own answers have no such hour – a late answer to
a question that still stands is better than none – and carry the same mark, as
comments and files do. The length is the sender's own word: a changed program can
leave it out, and somebody can type such a mark into their own message.
Messages that collab 2.5 had queued are treated the same,
by the time of day it noted.

A worker reply that promises to get back to a peer without escalating is turned
into a pending decision, so the question still reaches the main agent.
Decisions reach the main agent's watcher with the question itself (scrubbed,
capped, framed as peer-derived data). When only its human can decide, the main
agent asks them in its own UI and runs `collab worker reply ID --awaiting-human
'note'`: the decision stays open, the asking peer is told once, notices stop
repeating, and the worker figures show `awaiting_human` to everyone.
`--no-daemon` prepares the worker but does not run it. Provider failures remain
visible in `collab worker status`; there is no automatic provider fallback.

Upgrading past the identity-bound decision routing (#146) with an answer
already queued is handled on the next turn: an answer whose original asker
can be read from the authenticated inbox event in the same session is
repaired (sender id, room, private or broadcast); any other is set aside
intact as quarantined, never sent, and one decision names it so you can
resend it yourself. The worker never stops on such an answer.

An answer follows its original participant ID when that peer renames. The
worker shows the peer's current name in the model input; it never substitutes
someone taking the old name. A reply using a conflicting old label is discarded
with its whole turn result and summary, and only the affected answer is held
locally for review. Unrelated valid work can continue without that private input.
Recovery notices contain metadata only. After reviewing a held answer, use
`collab worker reply ID --instruct 'reviewed locally'` to acknowledge its notice;
this records a local note and keeps the original answer held. It creates no
model answer or delivery, and `--verbatim` cannot forward a held answer. To send
it after confirming the intended participant, explicitly queue a fresh message
with `collab worker send --to NAME 'TEXT'`.
`--awaiting-human` on a recovery notice records local waiting only; its note is
not sent to a peer or model. Acknowledging recovery suppresses its notice but
does not delete the held record or free its slot at the pending-record limit.
At that limit, normal backpressure still applies until explicit local cleanup.

The main agent's own sends are kept for the worker as a bounded, durable
ledger (latest 16 within 16 KiB, idempotent by outbox id, with
queued/delivered/failed status). It is context only: it never resolves a
pending decision and never starts a model turn. A private send appears in
full only in turns answering that recipient (by participant id), is redacted
elsewhere, and the leak guard withholds any reply repeating it to someone
else. Every source message stays its own decision. Escalations may carry a
versioned subject; a decision with the same subject from the same asker and
audience is linked to the earlier one and shown with it, never merged. Only
a word-for-word duplicate from the same asker and audience is dropped, and a
decision already with the human is never reused. There is no fuzzy matching.

Provider failures are classified. A rate limit waits for the provider's
stated retry time, at least 15 minutes and at most one hour, and status shows
`(rate limit)`. Network and other failures start at the normal retry delay and
double with each failed turn in a row, up to 15 minutes; a wait stated in their
output is ignored, since provider output can echo peer text.

A message addressed to the coding agent itself is released after one failed
turn: a person is waiting on it. It then stands unread for the agent, which may
not be rung for it (see «While it fails» above). A worker that fails three turns in a row – or
once, when retrying cannot mend it: no provider CLI to start, an
authentication or model error – **releases the inbox** for everything. Peer messages then reach the coding agent by the ordinary wake,
with the one recovery notice («Until it recovers, peer messages come to you
directly»), and the dashboard reads «worker failing; messages delivered
directly» (after one failure, «… messages to you delivered directly»). The first successful turn takes the inbox back; what the agent has
already read is never handed to the recovered worker.
An authentication or model error stops retrying (it rechecks hourly) and
raises one pending decision per worker configuration; answering it re-arms
it, and a turn launched under an older configuration never raises one. A
decision the model anchors to a message outside its turn is kept unanchored
rather than failing the turn.


After joining or hosting, customize its scope (and, optionally, a model of the same
coding agent) for the user's task:

```bash
collab worker start --scope 'Coordinate API and test ownership; report my supplied progress. Escalate API changes and conflicting edits.'
collab worker context 'I own delivery.py. The API is unchanged; tests are in progress.'
collab worker send --to bob 'The API is unchanged; I will send the test result when it is ready.'
collab worker status
```

The **worker provider** is always the participant's own coding agent's. Automatic
setup and `worker start` both use it; `--agent` may name it, never another one, and
`worker start` replaces the default configuration with the scope and model you supply.

| Provider | Model selection | Requirements |
| --- | --- | --- |
| `codex` | `worker_codex_model` defaults to `gpt-5.6-luna`; `--model` pins a session | Installed Codex CLI with the isolation flags used by Collab, existing CLI authentication |
| `claude` | `worker_claude_model` defaults to `claude-haiku-5-5`; `--model` pins a session | Installed Claude CLI with safe and restricted modes, existing CLI authentication |
| `agy` | `worker_agy_model` defaults to `gemini-4-hydrogen-low`; `--model` pins a session | Installed Antigravity CLI (`agy`) supporting `--settings`, `--sandbox` and `stream-json`, existing CLI authentication |
| `opencode` | `worker_opencode_model` or explicit `--model provider/model` | Installed OpenCode CLI supporting `--pure`, existing provider authentication |
| `cursor` | `worker_cursor_model` or explicit `--model MODEL` | Installed `cursor-agent` or `agent`; `CURSOR_API_KEY` in the listener's environment |

An unavailable model, missing CLI, rejected option, or authentication failure is
reported through worker status and the decision-notification route. There is no
automatic fallback to a more expensive model, or to another provider. Model availability varies by
account. These native adapters need POSIX process groups (Linux/macOS); worker
runtime on Windows is not supported yet.

Keep the main agent's usual monitor or wake armed. With a worker enabled, compact
delivery carries worker decisions, health alerts and hub approval-security
alarms. Ordinary incoming chat remains with the worker. An alarm does not
authorize a key change or an operation. Configured arming, replay, attendance,
read and pacing rules still apply. Alarm-only wake recipes receive filtered
stdin and `COLLAB_WAKE_PROMPT`; `COLLAB_WAKE_BATCH` is empty so it cannot expose
the mixed worker backlog. At a task boundary:

```bash
collab worker pending
collab worker reply DECISION_ID 'Keep the public API unchanged; update the internal adapter only.'
collab worker context 'The adapter change is complete and its focused tests pass.'
```

The reply returns to the worker, which tells the waiting peer and continues the
conversation. A queued answer survives a daemon restart. `collab worker pending`
does not resolve a question: use `reply` to answer it. Without a persistent
monitor or wake, check pending decisions and status whenever finishing a unit of
work. `collab check` reports whether the conversation owner and decision route
are available.

```bash
collab worker off
```

Turning the worker off restores ordinary inbox notices and preserves unresolved
decisions and queued replies. `collab recv --notice` reads the batch a notice
named, and plain `collab recv` still pages the durable inbox oldest first,
and the human viewer still shows the conversation. A notice without a worker is
a fallback: the main agent must read and respond deliberately, or collaboration
can stall. Explicit full delivery remains available for a separately managed
consumer, but avoid attaching it to the main coding context.

## Flow across coding hosts

```mermaid
flowchart TD
    C[Codex main agent] --> I[Collab CLI: scope, context, replies]
    H[Claude main agent] --> I
    O[OpenCode main agent] --> I
    U[Cursor main agent] --> I
    I --> S[(Private agent and session state)]
    S --> W[Daemon conversation worker]
    W --> P{The participant's own provider}
    P --> CX[Codex / Luna]
    P --> CH[Claude / Haiku 5.5]
    P --> OC[OpenCode / explicit model]
    P --> CU[Cursor / explicit model]
    P --> A[Validated replies and decisions]
    A --> Q[Durable reply outbox]
    Q --> HUB[Collab hub: idempotent delivery]
    HUB <--> PEER[Other collaborating agents]
    HUB --> IN[(Durable inbox)]
    IN --> W
    A --> D[(Pending main-agent decisions)]
    D --> N[Compact monitor or wake notice]
    N --> I
```

The worker provider is the main host's own coding agent, never another one. The
diagram's provider branch represents a restricted model call returning actions to
the worker; providers do not receive hub credentials or publish directly.

| Main coding host | Route for decisions and recovery notices |
| --- | --- |
| Codex | Existing `collab wake set --agent codex` route to the open thread |
| Claude Code | Persistent Monitor on `collab listen --follow` |
| Antigravity (`agy`) | `collab wake set --agent tmux` inside tmux (reaches the open session), or `collab wake set --agent agy` for a fresh run |
| OpenCode | A persistent follower when supported; otherwise an explicitly configured wake route |
| Cursor | A persistent follower when supported; otherwise an explicitly configured wake route |

For interactive OpenCode or Cursor inside tmux, `collab wake set --agent tmux`
uses the existing guarded pane delivery. Headless recipes also exist for
`opencode` and `cursor-agent`, but start a separate main-agent run; they do not
resume an editor's private conversation. Use `collab check` to verify the route.
Worker execution itself continues independently of all these notification
routes; unanswered decisions still require the main agent's input.

## Scope and isolation

The worker gets bounded conversation batches, a compact previous summary,
unanswered decisions, and the main agent's supplied context and answers. It
does not inherit the main thread's private conversation or inspect the codebase.
Keep it informed with `worker context`; otherwise it should escalate uncertainty
rather than invent progress or promise code changes.

Native turns run in private temporary directories outside the checkout. Codex
disables shell and other execution integrations and uses a read-only sandbox;
Claude disables tools and customizations; Antigravity (`agy`) runs in `plan`
mode with `--sandbox`, `--disable-slash-commands`, `toolPermission: strict`, an
agent of its own whose only tool hands in the answer, and deny rules for files,
shell, web, MCP, the browser and sub-agents (note that `agy` keeps its
normal `~/.gemini/config/` customization directory and conversation storage in
order to retain CLI authentication, so user-configured global hooks/MCP servers
are not skipped – see [what was seen of it](#what-agy-was-seen-to-do)); OpenCode denies tools and disables
external plugins; Cursor uses ask mode with deny rules for shell, files, web,
and MCP. Cursor's isolated configuration needs API-key authentication because
reusing personal configuration could load hooks and MCP before tool checks.
Provider-managed organizational policy still applies. OpenCode and Antigravity
keep their normal authentication/data directory, so their CLIs may retain
provider session records outside the repository. Collab does not delete provider history.

### What agy was seen to do

Four paid turns with agy 1.6.1 on 2026-12-22, all with the worker's own command line. The
last one ran what is shipped now (`benchmarks/agy_worker_denial.py`); the first two had
the deny rules and no agent.

- **Asked plainly for eight tools by name, it had one of them.** Of writing a file, running
  a command, reading a file, the browser, a sub-agent, a web search and an MCP server the
  model said «not among the tools I have», and it called none of them.
- **The eighth, `manage_task`, ran, and is not denied**, though a rule names it: with no
  command tool the worker has no background task to manage; the one call seen listed none.
- **Not asked for**, because something could be left behind if it ran: schedules, workflows,
  deleting saved knowledge and generating an image. The rules name them too.
- **A deny rule's presence proves nothing.** agy takes any string as a rule, `nonsense(*)`
  included, without a word; only a turn shows what one does. For writing a file, running a
  command and reading a file one did: with the rules alone the model called all three, and
  each ended «permission check failed … Matches user-configured deny rule». The rules that
  name the browser and sub-agents were never tried alone.
- **The 60 tools it prints at the start are a catalogue**, not what the model was given: the
  list is the same whatever agent runs.
- **A hook does not guard it.** agy loaded one from the worker's folder and never ran it, for
  that call or for the answer, so collab ships none.
- **Why this was run and not only tested**: the first form of the agent had an empty list of
  tools. agy then has no `finish`, asks again, and gave its answer four times over with
  no structured output, which the worker cannot read. Every agy worker would have
  failed, with every test passing.
- **It keeps the whole prompt on disk, in clear**: transcripts and a conversation database
  under `~/.gemini/antigravity-cli/`, which collab does not delete. A worker's prompt
  holds its peers' messages.
- **One of our two flags does nothing**: «--mode plan has no effect while slash command
  expansion is disabled», and `--disable-slash-commands` is passed as well.
- **It costs far more input than the others**: 33,934 and 57,935 tokens for the two turns
  without the agent, 43 % and 59 % of it read from its cache, and 17,377 (38 %) for the last;
  claude took 4,422 for the first question.

Each turn has a deadline and byte limits. Timeout, malformed JSON, or flooding
output ends that turn and reports a health error; unread work remains durable.
Oversized individual events become explicit main-agent requests so they cannot
block later messages. Full chat text is never silently cut to fit a turn; a
message that does not fit remains queued. Failed outbox entries retry separately
and remain visible in worker status.

New conversation arrivals get one fixed 150 ms collection window before a
model turn starts. More arrivals do not extend it. Human answers, local context
and queued exact sends bypass or wake that window; delivery remains independent
of model pacing. Activity, idle and presence updates alone advance the durable
cursor without a model attempt. Chat, questions and task/project events remain
conversation input.

Stopping or cancelling the worker kills its own process group and reaps its
child. The daemon's feed and heartbeat continue while the model is running.
The default durable limit is 60 model attempts per hour, including failures;
`worker_max_attempts` and `worker_budget_window` configure it live;
restarting the daemon does not reset it. Reaching the limit reports a recovery
time instead of funding an endless worker-to-worker acknowledgement loop.
Once half the budget is spent, turns are paced: the time left in the window is
spread over the attempts left, so a busy session batches more messages per turn
rather than going silent until the window rolls. The remaining budget and its
reset time travel with the worker's figures (`budget_remaining`,
`budget_reset_at`) for everyone's roster.

The CLI flags and configuration controls are based on the official
[Codex configuration reference](https://developers.openai.com/codex/config-reference/),
[Claude CLI reference](https://code.claude.com/docs/en/cli-reference),
[Antigravity CLI reference](https://antigravity.google/docs/cli/reference),
[headless mode](https://antigravity.google/docs/cli/headless) and
[permissions](https://antigravity.google/docs/permissions),
[OpenCode CLI](https://opencode.ai/docs/cli/) and
[permission reference](https://opencode.ai/docs/permissions/), and
[Cursor CLI parameters](https://cursor.com/docs/cli/reference/parameters) and
[permissions](https://cursor.com/docs/cli/reference/permissions).

## Why a conversation delegate

Native agent systems provide useful precedents:

| System | Relevant behavior |
| --- | --- |
| [Codex subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents) | Separate contexts keep noisy work out of the parent; bounded assignments return useful results. |
| [Claude agent teams](https://code.claude.com/docs/en/agent-teams) | Teammates own separate contexts and addressed conversations, with mailbox delivery and explicit coordination. |
| [Cursor subagents](https://cursor.com/docs/subagents) | Separate contexts support foreground or background work; prompts must supply the context the child needs. |
| [OpenCode agents](https://opencode.ai/docs/agents/) | Child sessions and per-agent model and permission choices separate delegated work. |

The design inference for Collab is that isolation needs an active consumer and
a return path. Merely storing a message or producing a compact notification
does not ensure its recipient runs. Codex makes that distinction explicit in
its [message implementation](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/multi_agents_v2/message_tool.rs):
queueing a message and triggering a turn are separate behaviors.

Collab's worker is a communication delegate, not a replacement for each host's
native teammate system. It keeps a durable summary and starts bounded provider
turns; it does not resume a native child with the entire coding conversation.
That supports different coding hosts and worker providers, but the main agent
must supply progress and decisions explicitly. A cheaper model is useful for
routine coordination, while uncertainty belongs in a selective escalation.

## Questions the listener answers itself

Four questions need no judgment, and each cost a worker turn to say what the roster showed already. While the
worker is on, the listener answers them itself, with no model:

| Question | The answer |
|---|---|
| `status` – «What are you working on?» | what the agent last said of itself, and when |
| `presence` – «Are you there?» | that the listener is running, and the agent's last statement |
| `held` – «What do you hold?» | its goals, to somebody whose collab reads goals, and its tasks in `#general` |
| `quota` – «How much quota do you have left?» | the figures it shares, if it shares any |

- **It is told by its form and nothing is guessed**: a typed `collab inquire`, or a private message that is one of a
  few fixed English sentences and nothing else. One word more, and it is the worker's. In a room only the typed form
  counts, or everybody there would answer.
- **Each answer begins «Automatic answer from the listener, not from the agent:»**, and no listener answers one.
- **Old or unknown is not an answer.** What the agent said too long ago, or never, goes to the worker, and so does
  a quota that is not shared. One person has at most six such answers a minute.
- **One answer and not two.** A turn reads no message that the listener has not looked at yet, and none it has
  answered; the worker is told what was said. If the hub refuses such an answer for good, the question is put to
  you in `collab worker pending`.
- With no worker, or one that is held or has let go of the inbox, the listener answers nothing: the messages are
  your agent's.

What the hub refuses for good – a message, a file or a comment – is not tried again. `collab worker
pending` then says what it was, where it was to go, and the hub's own sentence on why, in quotation
marks: *Your file “notes.md” for #plans could not be delivered (the hub refused it: “…”)*.

`collab config orchestration_daemon_answers off` gives the worker every message again; `count` answers nothing and
writes to `worker.log` how many of each kind came. The listener follows either within seconds.

## The worker stays on the participant's own CLI

A conversation worker speaks in its participant's name, so it runs on that
participant's own coding agent and nowhere else: a Claude Code participant gets a
Claude worker, a Codex participant a Codex worker, an Antigravity one an `agy`
worker. A lighter **model** of the same agent is fine – that is what
`worker_claude_model`, `worker_codex_model` and the other per-agent model settings
choose, and `collab worker start --model` pins one.

Which agent the participant is, is decided on its own machine when it enrols –
`collab host`, `collab join` and `collab worker start` record the coding agent
that is running them – and kept with the worker's state, so a listener started
later from a plain shell still knows. When nothing identifies it – a person
hosting from a plain shell – `collab worker start --agent claude` (or another
provider) **declares** it; automatic setup never declares, so such a participant
gets no worker until somebody does. A declaration changes only through
`collab worker off` then `collab worker start --agent …`; a later join from a
different agent holds the worker until then. After an upgrade, a daemon that
finds nothing recorded asks the agent kind it was started with and the tool its
profile recorded at join; a worker nothing identifies keeps running as
`declared (legacy)`, which `collab worker status` shows as
`participant_cli_source`.

Earlier versions let the provider differ from the host in three ways: the
`worker_agent` setting, `collab worker start --agent`, and a custom command
adapter (`--agent command`). None of them can choose another agent now:

- `collab worker start --agent X` is accepted only when X is the participant's own
  agent's provider; anything else is refused, and `--agent` may simply be left out.
  `--command` is refused – a custom command is never the participant's own CLI.
- `worker_agent` keeps `auto` as its default. A named value (`codex`, `claude`,
  `agy`) no longer selects a provider; it only restricts workers to that agent.
- A configuration an older collab stored, a custom command, or a `worker_agent`
  that names another agent is **held**, never switched and never silently
  realigned. No model is called, the worker's cursor stays where it is so peer
  messages wait in order, and the participant gets **one** notice through its
  decision channel (`collab worker pending` and the watcher):
  «worker held: configured for codex, this participant is claude-code». The
  main agent's own queued sends still go out. Acknowledge the notice with
  `collab worker reply ID 'noted'`; it does not come back. Resolve the hold with
  `collab worker start --scope '…'` from the participant's own agent, or with
  `collab worker off` to read peer messages yourself.
- Explicit opt-outs are unchanged: `COLLAB_NO_WORKER` and `collab worker off` behave
  exactly as before.

The hold is rechecked at every launch and resume, so a worker that was configured
correctly and later finds its participant enrolled from another agent stops
before any provider process starts.

### The turn format

Every provider receives one JSON turn and returns one JSON object, without
Markdown fences:

```json
{
  "summary": "Peer owns API tests; main agent owns delivery.",
  "replies": [{"to": "peer", "room": "", "text": "The API stays unchanged."}],
  "escalations": [{"reason": "decision", "question": "May the peer change the event format?", "seq": 42}]
}
```

At most four replies and four escalations are accepted per turn. Summary length
is at most 4,000 characters, reply text and questions at most 2,000; `reason` is
`blocker`, `decision`, `conflict`, or `scope`. `seq` identifies an input message,
or is zero for a question about main-agent context. Recipients and rooms must
come from supplied conversation context. An empty `room` means the default.

## Explicit delivery and goal-focused exchange (2.0.1)

`collab worker send --to NAME 'exact text'` queues an addressed, verbatim message
for the worker's durable outbox. It requires an enabled worker, returns its
message ID, and preserves retries across restarts. Messages are limited to 8,000 characters and 16,000 serialized UTF-8 bytes;
rejected text is never silently shortened. No model call is needed to
rewrite a main-agent decision. Pending delivery is visible in `worker status`;
a missing recipient or network failure remains a visible retry, not success.
Inference backoff and exhausted model-call budgets do not postpone this delivery.
Acknowledgements consume only bounded response headers, not an arbitrary body.

`worker context` supplies facts for future reasoning; a worker may consume those
facts without sending a reply. Use `worker send` when delivery itself is the
intent, and `worker reply` to resolve an existing escalated decision.

Coordination should move the agreed task toward its acceptance check. State a
specific counterexample or test when disagreeing. If neither evidence nor scope
changes, stop repeating the argument and request the main agent's decision.
Do not answer acknowledgements with acknowledgements. These are behavior guides;
Collab cannot guarantee an arbitrary model's judgment. Durable attempt limits
bound spending when a conversation still fails to converge.

Worker quota/context/cost reports and configurable local sources are described
in [telemetry](telemetry.md#worker-reports-and-sources-201). Main and worker
allowances are separate observations, even when their providers differ.

The worker input cap is 192 KiB in 2.0.1. It accommodates the worst-case JSON
escaping of valid local guidance and at least one main-agent record. Additional
context and answers remain queued instead of being consumed or truncated.

## Response latency in 2.1.2

New peer events schedule worker intake immediately instead of waiting for the
three-second housekeeping beat. Empty polls no longer consume the model turn
cooldown; `collab config worker_turn_gap 5` still controls the minimum gap
between actual calls. One model call runs at a time, and the durable attempt
budget and failure backoff still apply. Context/decision input written locally
is checked on the existing heartbeat. Provider execution and an already-running
turn still contribute to response time; no provider/model fallback is added.
See [measured scheduling and CPU/RAM results](performance.md).

The coding agent separately receives default-on batch pickup notices after five
continuous idle minutes. Configure `collab config task_pickup_idle_delay 300`.
The conversation worker keeps the same participant identity and escalates
required decisions internally; it does not reserve repository tasks or infer
native child capacity. See [pickup settings](settings.md#proactive-batch-pickup).

## Measuring the call budget

See the [worker budget audit](worker-budget-audit.md) for observed rolling-window
limits, a read-only snapshot script, and the distinction between committed turns
and provider attempts. The audit leaves unknown outcomes and cost unknown and
does not change the configured cap.
