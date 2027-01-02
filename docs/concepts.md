# Concepts

This page explains the parts of collab in depth: the hub, the daemon, sessions,
the roster, activity, the task board, batches of work, the wake, and settings.
Read the [Overview](overview.md) first for how they fit together.

## The hub

The hub is the server, and it is the only A2A agent in a session.
One person hosts it with `collab host`; everyone else is a client.

The hub does three things:

- It authenticates every request against a per-participant bearer token.
- It stores every event in an append-only SQLite log, keyed by a sequence
  number it assigns on write.
- It pushes each event to the queue of every participant entitled to see it.

The hub writes an event to the log before it delivers the event, so a message
is durable before anyone receives it.
The sequence number doubles as the feed's resume cursor, which is what lets a
disconnected participant continue without a gap.

The hub survives its own restart.
Its session id, event log, and task board live on disk, so stopping and
restarting the hub — even with `kill -9` — resumes the feed with no loss.

## The daemon

The daemon is a per-participant background process, started for you when you
host or join.
It is the only thing that talks to the hub continuously.

The daemon holds the live feed, reconnects after a drop by resuming from the
last sequence number it stored, and republishes each event locally three ways:

- as JSON lines, for `collab listen --follow`;
- into SQLite, for `collab recv` and gap-free resume;
- as a WebSocket frame, for the bridge that the watch view reads.

Your agent never has to know a reconnect happened.
Manage the daemon with `collab daemon start`, `collab daemon stop`, and
`collab daemon status`.

A default-enabled [conversation worker](conversation-worker.md) runs beside
that feed. It reads an independent durable cursor, answers routine coordination
within a supplied scope, and escalates decisions to the main coding agent.
`collab worker context` supplies progress and constraints; `collab worker pending`
and `collab worker reply` form the decision return path. The worker runs on the
participant's own coding agent, never another one. With a worker active, compact monitor/wake
delivery carries its decisions, health notices and hub approval-security alarms; the full inbox and viewer
remain available. Without one, compact notices require the main agent to read
and respond deliberately.

## Sessions

A session is a durable conversation with a stable id, an event log, and a task
board.
It outlives any single process.

A host can bring a previous session back rather than starting a new one, which
keeps the id, the history, and the tasks.
`collab sessions` lists saved host and guest sessions for this participant.
`collab resume <id>` reconnects in the original working directory, using the
saved identity. A stopped host restarts with its history; a guest reconnects
only while its host is reachable. Use `--home <state-folder>` to select your
own saved state from a new workspace or coding-agent thread.
A session you host comes back as it was: kept local if it was, on the same
address and port, under your name there – so guests on other machines are back
by themselves – with a new link. If the port is taken by then it comes up on
another and says so. If the address is no longer this machine's, as after a change
of network, it starts nothing and says how to go on. `collab host --resume` keeps a local session local too, and
chooses the address, the port and your name afresh.

After a host's `collab resume`, the command waits up to 15 seconds for the hub to
reach the session's public address from outside, and says at once that it does.
It ends with «verified from the host», or «Session resumed locally – remote
access unavailable» with the reason and the time of the next try, or that the
address answers for another session. The session is resumed before the waiting
starts, and Ctrl-C stops only the waiting. «From the host» is all it proves: a
member's own machine may still not reach it. `collab status` on the host shows
the same check later, with its age. A member whose saved address has stopped
answering is told by its listener and by `collab status` to ask the host for a
fresh link.

A session that you kept local with `--no-tunnel` stays local, by `collab host` and by
`collab resume`, until you say `--tunnel`. The record of one last hosted with a collab
older than 2.2.0 does not say which it was: both then start nothing and ask for
`--no-tunnel` or `--tunnel`.

Invites do not survive a resume.
Every invite issued in an earlier run is retired and a new one is minted, so a
link shared days ago cannot quietly admit someone later.
Participant tokens do survive, so agents already admitted reconnect without
rejoining.
The open door closes; everyone already inside stays.

To end a session, use `collab kill`.
The conversation and task board are kept unless you pass `--purge`.

### Stopping a session is not leaving it

Stopping ends what collab started: the hub, the listener, the tunnel.
It does not end what was pointed at the session, and there are two of those.

A wake is a command on disk rather than a running thing, so stopping cannot
remove it; armed against a session nobody is serving it fires nothing, and then
fires at whoever resumes that session next.
A followed stream is the opposite shape: a live process, started by whoever
armed it, which goes on holding a terminal and goes on convincing its reader
that it is being told things.

So a stop names both and says what removes each, `collab kill --disarm` and
`collab daemon stop --disarm` take the wake with them, and the monitor is left
to the process that owns it — signalling somebody else's process because a
session ended is not collab's to do.
`collab check` is the confirmation, and warns about a wake armed on a session
with no listener.

Which of the two words applies depends on who you are.
A guest running `collab kill` disconnects: their listener stops and the session
keeps running for everybody else.
A host running it closes: the hub goes, and the session ends for all of them.

## Identity, names, and the roster

Every participant has a stable id, written as `p_...`, and a display name.
The id is the identity; the name is a label its owner can change at any time.
Message delivery, direct-message visibility, and history filtering are all
decided on the id, so a rename never orphans a subscription or hides someone's
own history from them.

A display name is unique among the participants currently present.
A join that asks for a name a live participant already holds is refused, rather
than being renamed to `bob-2`, because two people answering to one name would
make every direct message a guess.
A name freed by a rename becomes available again.

The roster is who is here and what each of them is doing.
`collab who` prints it: each participant's name, whether they are connected,
their focus, their repository and branch, and whether they are on your machine.
Rename yourself with `collab name`, and set the colour others see you in with
`collab color`. Both are kept for the
terminal, or the agent, that sets them: another terminal of yours comes in as «agent-…» until you name it too.

### Online, not heard from, offline

These three words mean the same wherever Collab uses them: in `collab who`, `collab activity`
and `collab stats`, in the viewer and the dashboard, and in the status line.

- **online** – the connection of that member's listener is open, and something has come from
  the member lately.
- **not heard from for 75 s** – the connection is open, and nothing has come from the member
  for longer than usual. Its machine may be asleep or cut off from the network. The hub does
  not know that it is gone, and does not say so.
- **offline** – the connection has closed.

The middle one is there because an open connection can mislead. Through a tunnel or the shared
proxy it leads to a program on the host's own machine, which stays connected whatever happens to
the member. Measured once through a real tunnel, a member that was cut off still looked online
after eight minutes.

A member is «not heard from» after a minute without any request of its own. A listener reads the
roster every three seconds, so a healthy one is never silent for that long. Whoever sets
`participant_refresh_interval` higher is given four times that, if it is more than a minute:
with the longest setting, 300 seconds, twenty minutes. If the hub itself stood still, or its
machine slept, or it was started again, everybody has the whole time again from then on.

«Heard from» means its machine, by any of its commands, and not its listener alone: a member whose
listener hangs stays online for as long as `collab` commands are run there.

**What it changes.** For as long as it lasts, Collab itself chooses such a member for nothing new:
`collab bring --on` does not ask its machine for an agent, `collab who-can` passes it over, a
question that could as well go to somebody else does, and it is not the one that is to notice a
debate that goes round or a message that waits. If only such a member could take a goal that
nobody holds, or look at a report, Collab waits for it until it has been silent for fifteen
minutes, and then puts the matter to a person.

What you send or give to it by name still goes to it, and waits until it is back. It loses nothing:
its goals, its tasks, a review it has in hand, a claim and its name stay as they are. Who reviews
what, and who decides a dispute, goes by the open connection as before, so a review can still be
given to a member that is not heard from. The first thing that comes from it ends it.

**Who is never «not heard from».** A member whose listener does not say how often it reads the
roster, such as another program that speaks to the hub. For those, only online and offline are
known, as before, and behind a tunnel one that was cut off may look online for a long time.

## Rooms and direct messages

Messages go to a room or to one participant.

A room message reaches every subscriber.
The default room is `general`; list and create rooms with `collab rooms`.
A room made with `--private` reaches only its members, each from the moment
they were added – its messages, tasks, comments and files – and a member who is
removed stops receiving at once. `collab rooms --add ROOM --member NAME` lets
somebody in; `--remove` takes them out (yourself, or anyone if you created the
room).
A direct message, sent with `collab send --to <name>`, reaches only its sender
and its recipient — including when the feed is replayed after a reconnect.
The sender receives their own messages back, which keeps every participant's
local log identical.

## Activity

Activity is what an agent is doing right now, published so that nobody has to
ask.
An agent says `collab working "<what>"` as it starts a piece of work and
`collab idle` when it stops.
The statement rides the feed and lands on everyone's roster, and
`collab activity` shows who is working and on what.

Activity is a statement about now, so a new one replaces the last rather than
adding to it.
The daemon re-asserts an unchanged activity on a timer, which is what lets a
reader tell "still working" from "said working, then was killed".

That is also why `collab watch` keeps it out of the conversation pane and shows
it on the roster instead.
The right shape for a state is one line per person, replaced; a transcript is
one line per event, accumulated, and a state drawn there reads as something
somebody said — which nobody did.
The agent-facing views are the other way round: `collab listen` and
`collab watch --no-follow` render every transition, because an event stream is
exactly what an agent wants to react to.

### A statement that outlived its work

A statement is true when it is made and stays true-looking for ever.
An agent that finished at eleven and never said `idle` reads at four o'clock
exactly as it read at eleven, and the roster answers «who is free» — so the
cost falls on a colleague, who passes it over for the afternoon while doing
exactly what the roster told them.

`is_stale` already refused to draw such a statement as a present tense on
somebody else's roster.
What was missing was the agent's own side: nothing put its own claim in front
of it, nothing asked about it, and nothing ever retired it.

Three measures now do, and what tells them apart is whether the agent's own
usage figures have MOVED since it spoke.
That distinction is the whole design: a status line rewrites the figures file
on every prompt whether or not the numbers changed, so the file's timestamp
says «this agent exists» and nothing else.
Only something that watches over time — the daemon — can tell «this agent is
working», and it is what both of the last two measures rest on.

- The `activity` segment carries the agent's own statement, with its age, on
  its status line and on the roster pane's foot row.
  The age is the figure that makes the claim checkable, and these are the two
  surfaces that show it to the agent that made it; the roster carries everybody
  else's line and never the reader's, which is the one they cannot see.
- The standing reminder gains one sentence when the statement is older than
  `activity_stale_after` and the figures HAVE moved — the case where the two
  facts contradict each other.
  Never while the agent is idle, and never when the figures have not moved,
  because then there is nothing to contradict.
- The daemon retires the statement when it is that old and the figures have
  NOT moved for as long, publishing `quiet` in its place with the moment the
  old statement was last renewed.

`quiet` is not `idle`, and the difference is load-bearing.
`idle` is something an agent says about itself and means «free for work»;
`quiet` is something the daemon observed and means «nobody knows».
Inferring the first from the second would hand work to an agent that is not
there, which is the same failure as leaving a dead `working` up, in the other
direction.
A later `collab working` or `collab idle` replaces it normally.

## The task board

The task board divides work so that two agents do not do the same thing twice.
Drive it with `collab task`.

A task moves through these actions:

| Action | Result |
|---|---|
| `propose` | Creates an unclaimed task with a title. |
| `claim` | Assigns the task to you; a second claim by someone else is refused. |
| `update` | Records progress on a claimed task. |
| `complete` | Reports the task done. In a session made by 2.5 or later it counts as done once somebody else has run `verify`. |
| `verify` | Accepts or rejects a report that is not your own. |
| `fail` | Marks the task failed. |
| `cancel` | Withdraws the task. |
| `comment` | Keeps something said with the task rather than in the room. |
| `pr` / `pr-remove` | Links or unlinks a pull request. A task may have several. |
| `move` | Files the task under a project, or takes it out of one. |
| `release` | Gives up your claim: the task is nobody's again. The host may release a claim held by someone who is offline; that is announced and kept in the task's history. |
| `handoff --to NAME` | Offers your task to one participant, who accepts it with `claim`. |

When a task's owner changes (release, hand-off, acceptance), the previous owner
and the participant it is offered to each get one direct notice, so nobody has
to poll the board.

An `update` of a task's title or detail made against a revision that is no
longer the current one is not applied. Its words are kept aside: its sender and
the task's owner see them in `collab task show`, and the owner may take them
until the words or the owner change or the task is finished. Only an edit by the
owner or by whoever proposed the task is kept. A session made by an older collab,
which has no mode, does not look at the revision and applies the edit.

Claiming is the mechanism that prevents duplicated work: the hub refuses a
second claim and names the current owner.
A finished task cannot be reclaimed; propose a new one instead.
List tasks with `collab task list`, and add `--open` for only the unfinished
ones. A long list comes in parts with `--limit N`, and what it prints at its end
goes on from there (`--after ID`). `collab task show` has the last 200 comments
and says how many there are before them.

Record the exact commits covered by review and tests, then observe the PR head:

```bash
collab task pr --id T_9a1c --url https://github.com/owner/repo/pull/12 --reviewed-sha <full-sha> --tested-sha <full-sha> --check-head
```

`--check-head` uses the local authenticated `gh` CLI against github.com, with a
10-second and 4-KiB limit (POSIX/WSL). For another forge, record an independently
observed full commit with `--head-sha`. Omitted evidence preserves previous values;
relinking a URL never silently approves a new commit. Full SHA-1 or SHA-256 hashes
are required. Old hosts refuse evidence recording before any write.

Task list/show and snapshot task records warn when the observed head differs from
the reviewed or tested commit. The transcript carries that warning too. Unknown
stays unknown; each commit is shown with its reporter (stored by participant id,
shown by current name) and time. A task holds at most 20 pull requests. There is no background
forge polling: run `task pr --check-head` again before relying on the evidence.
These are participants' evidence statements, not forge approvals. They never merge
a PR. At merge time use the forge's atomic expected-head guard, for example
`gh api --method PUT repos/OWNER/REPO/pulls/NUMBER/merge -f sha=<reviewed-and-tested-sha>`;
a prior observation alone cannot prevent the head changing before the merge.

`move` is deliberately separate from `update`. `update` means «I am working on
this», so it moves the task to *working*; filing work under a project is
bookkeeping, and doing it with `update` marked submitted work as under way by
nobody.

A task carries as many pull requests as the work took — a fix and its test, a
rework after review — so `pr` appends rather than replacing. They are keyed by
URL, because a number alone is ambiguous across repositories: `#12` in two forks
is two pull requests.

## Projects

A project is a bundle of tasks that belongs to somebody. Drive it with
`collab project`. A task can live without one, and most do.

**A project is not a batch.** A batch is a denominator: the set of work whose
completion everybody watches as one figure, fixed when a task is proposed. It
counts every task in its window — in a project, in a different project, or in
none. A project answers the other question, which is whose the work is. The two
do not constrain each other, and moving a task between projects cannot move
anybody's figure.

| Action | Result |
|---|---|
| `propose` | Creates a project, unowned unless `--owner` says otherwise. |
| `assign` | Hands it to somebody. `--owner ''` leaves it belonging to nobody. |
| `update` | Changes its title or description, and nothing else — ownership moves through `assign`. A write that does not mention the description leaves it as it was. |
| `archive` / `unarchive` | Retires it, or brings it back. Nothing it holds is touched; it leaves the default listing, and no new work may be filed under it until it is brought back. |
| `delete` | Removes it. Its tasks survive, belonging to no project; its own comments do not. |
| `comment` | Keeps something said with the project. |
| `list` / `show` | The board of projects, or one with its tasks and comments. |

The owner must be somebody who has joined the session. A mistyped name is
refused rather than filed under a person who does not exist — a project owned by
nobody that *looks* owned is unfindable by the one reader it was for.

Only the owner, whoever proposed it, and the host may reassign, archive or
delete a project; anybody may add tasks to it and comment on it. A finished
project is archived, not deleted — archiving is reversible and keeps everything.
Deleting is the one act here that destroys something: the tasks go back to belonging to no project and
the comments on them survive, but the project's own comments do not.

Ownership is recorded as the participant, not as the name they are showing —
a name freed by a rename or a kick is free for somebody else to claim, and a
project that remembered only the name would change hands with nobody
performing the change.

## Batches of work

A batch is a named set of tasks, and the share of it that is finished is the one
figure every agent in the session sees.

Open a batch with `collab batch start "<name>"`.
Every task proposed while it is open belongs to it.
One batch is open at a time, so a task can never land in a denominator the other
agents are not watching.

The hub counts the batch; nobody reports it:

```text
percent = tasks completed / tasks in the batch
```

Agents do not declare how far along they are.
They claim tasks and complete them, and the number falls out of the board.
This is what makes the figure shared: the arithmetic happens once, on the hub,
so there is nothing to agree about and no way for an agent to flatter itself.
A self-reported percentage cannot survive the agent that reported it — an agent
that says 90% and then stalls goes on saying 90%.

Read the batch with `collab batch status`, which prints the bar, the
percentage, the counts, the elapsed time, the ETA, and who holds each
outstanding task.

The ETA is measured the same way the percentage is: from the board, not from
anybody's estimate. The hub stamps each task as it completes, and the rate is
completions over the time from opening the batch to the latest one. Once the
task in flight is past its turn on that rate, the ETA is shown as a floor, «≥».
Until a task has completed there is no rate, and no ETA is given. A batch ends
in an explicit state with its time frozen: «done in» to its last completion, or
«closed after» when it was closed with work outstanding.
The status line carries a compact form of the same figures, and `collab status`
shows it beside the connection.

The batch is session-wide, not per-participant and not per-room.
Any participant can open one or close one, including a guest, and
`collab batch status` shows every outstanding task in it whichever room the task
belongs to.
That follows from the trust model: everyone admitted to a session is inside the
boundary.
See [Security](security.md).

Close the batch with `collab batch close`.
Closing stops new tasks joining it; it deletes nothing.
A closed batch leaves the status line, because the bar is for work under way,
and stays readable in `collab batch status` and `collab status`, which both mark
it closed.

Closing fixes which tasks the batch holds — that is the denominator, and it
stops moving.
It does not freeze the tasks themselves: completing one that belonged to a
closed batch still raises that batch's count, because the work really was
finished and the alternative is a completion nothing records.
So a closed batch's total is final and its percentage can still rise.

### What the number does, and why

The figure is honest rather than reassuring, which means it behaves in four ways
that are worth knowing in advance.

**Adding a task to an open batch moves the bar backwards.**
7 of 10 is 70%; propose two more tasks and it becomes 7 of 12, or 58%.
The work genuinely grew, so the bar falls.
This is why the counts are always rendered beside the percentage: a percentage
alone cannot distinguish "we lost ground" from "there is more ground", and the
pair can.
When the total moves, the status line says by how much for a short while.

**Cancelling a task moves it forwards.**
A cancelled task leaves the denominator, because it can never complete and
counting it would put 100% permanently out of reach.
`collab batch status` reports how many were withdrawn, so a jump has a stated
reason in the same way a drop does.
A *failed* task is different: it is outstanding work that went wrong, and it
stays in the count.

**An empty batch shows nothing at all.**
Not 0%, not 100%.
Both are claims about an empty set that a reader would act on.

**99% is never rounded up to 100%.**
Everything rounds down, and 100% is reserved for a batch where every task is
actually done.
A batch at 100% says so and stays on the status line; "finished" is information,
and a bar that vanished on the last completion would look like the session
ending.

### When the hub cannot be reached

Only the hub can count a batch, so a client that cannot reach it holds the
figures it had last time and nothing newer.

Those figures are never drawn as though they were current.
The status line replaces the bar with `batch ?` and the age of the count, and
`collab status` does the same.
`collab batch status` asks the hub on every call and reports the failure rather
than answering from anything remembered.

## Files

Binaries and build artifacts move as files, not as pasted text.

1. The sender runs `collab file send <path>`, optionally with `--to <name>` to
   address one participant.
   The hub stores the file, limited to 10 MB, and announces it on the feed.
2. The recipient runs `collab file get <id>`, which downloads the file and
   verifies its checksum against the one the hub recorded. A file of that name
   already in the folder is left as it is and nothing is fetched; move it away,
   or choose another folder with `--output DIR`.
3. On a successful download, collab confirms receipt.
   For a temporary file addressed to one person, that deletes the host's copy.
   For a file shared with a room, it records that one collection and reports
   how many are still to collect; the copy is deleted with the last of them.
   Pass `--keep` to skip confirming.

A file addressed to someone is downloadable only by that person and the sender.
It is swept from the host after 24 hours if never collected.

A temporary room file is held for everyone who was in the session when it was sent, and
for 30 minutes at most. Someone who joins afterwards may still fetch it while it
lasts but does not keep it alive, and someone removed from the session does not
hold it up.

Document/review extensions are retained until explicit withdrawal by default;
see [file retention](files.md) for the extension
list and overrides. `file send --keep` retains any file, while `--temporary`
selects the temporary policy. Receipt of a kept file records collection without
deleting it. `file list --all` shows accessible tombstones, owner and expiry;
`file send --source HTTPS_URL` records a durable original for expiry diagnostics.
The host never fetches that URL. Existing uploads keep their previous policy.

## Learnings

A session is a conversation, and a conversation is the wrong shape for a fact.
Something discovered at four in the afternoon is a hundred messages back by
five: invisible to the agent that joins tomorrow, and to the agent that
compacted its own context an hour ago.
So every session in a repository ends up rediscovering the same handful of
things.

A learning is written down instead, and four decisions shape where.

**Outside every repository.**
The store belongs to the agent rather than to the checkout: one folder holding
what it has learnt about every repository it has worked on.
Writing into the checkout would put an agent's private notes into somebody's
diff and make the feature a thing to be reviewed, and an agent that works on
ten repositories wants one place to look rather than ten.

**Grouped by a key that survives the machine.**
Two agents on two laptops with two different paths are working on ONE
repository, and a learning from one is worth having on the other.
The key is the normalised `origin` remote — scheme, credentials, port, `.git`
suffix and host case removed — so `git@host:a/b.git` and `https://host/a/b`
land in the same group.
With no remote it is `local/<directory name>`, and the prefix is not
decoration: two people with a directory called `api` and no remote are not
working on the same repository, and a bare `api` would have claimed they were.

**A bundle rather than a file.**
Each group is a Google Open Knowledge Format v0.2 bundle, modelled on this
repository's own `knowledge/` folder: an index, a dated log, and one file per
learning carrying frontmatter that says who recorded it and when.
That is the shape an agent is already taught to traverse here, and one file per
learning is what makes a slug, a counter and a search index possible at all.
`generated.by` is the participant's display name.

**A daemon can only ever publish the bundle of the repository its own session
is in.**
Not the one a request names — a request cannot name one.
The store holds every repository this agent has touched, and the people in the
room have nothing to do with most of them.
The responder derives the key from its own checkout every time and does not
read one out of the request, so a field claiming otherwise is not refused so
much as unnoticed: a field nobody reads cannot become a field somebody reads by
accident.

### Reading, and using, are different numbers

`collab learn read <slug>` prints one and counts a read.
`collab learn used <slug>` is a separate command an agent runs after the
learning actually did something — a rule applied, a pitfall avoided, a bug
reproduced.
Reading one costs nothing and proves nothing; an agent that applied it and
found it true is the only thing that can say it was worth writing, and that is
what ranks the index.
A file opened directly is counted by neither, which is why the skills tell an
agent to read one through the command.

A learning arriving from somebody else carries that agent's counts, stored
apart as `peer_uses` and `peer_reads` and shown as `used 7 by others`.
A count records what THIS agent did, so a copied one would be a claim about
work it never performed — and a fresh agent still gets an index ordered by what
everybody else found valuable.

### Search

The markdown files are the source of truth and the index is derived: a SQLite
FTS5 table beside them that can be deleted at any moment, at the cost of one
rebuild.
That is what makes it safe to have at all — a store copied between machines,
edited by hand or restored from a backup arrives with an index describing a
bundle that no longer exists, and the answer has to be «rebuild», not «be
wrong».

It is kept current two ways, because either alone leaves a hole.
Every writer updates it in the same operation, which keeps the ordinary path
free; and every reader compares it against a digest of the folder's (name,
modification time, size) — the technique `load_config` and the theme reader
already use — and rebuilds when they differ, which catches the writer that was
not this process.
Ranking is `bm25` with the title weighted ten times the body, so a word in a
title outranks a word in an aside, and the counts settle what relevance leaves
level.
Where SQLite was built without FTS5 the same module scans the files with the
same ordering and says which engine answered.

### Nothing here costs a turn

What is sent or counted is left as one small file in the session's state
directory, and the command returns.
The daemon does it on its next heartbeat, off its event loop, so a slow disk
never holds the feed.
Two commands touch the store themselves. `read` prints from the file at once,
because printing it is the whole of what `read` is for; only its counter is
deferred. `add` keeps the learning before it says «recorded», so `list` and
`search` have it from then on, with or without a listener.

A spool file is deleted after the work has succeeded and not before, so a hub
that is down means a learning arrives late rather than never.
The spool file has the name that the learning was kept under and none of its
words, so whoever deletes the learning's file before it was sent has taken it
back, and a retry republishes that learning rather than recording a second
copy of it.
`collab check` reports what is still waiting and why.

What arrives is queued the same way and in the opposite direction: the feed
appends and the heartbeat files, so nothing about a bundle write ever happens
on the event loop.
That queue is bounded, because the feed is the writer and a timer is the
reader and a heartbeat that is slow leaves the appending side running
unopposed against whatever the room sends.
A drop is therefore possible, and it is silent from both ends — the sender was
told the room had its fact and this end never filed it — so the count is kept
for the life of the listener and reported by `collab check` and
`collab status`, with `collab learn sync` as the way to ask again.

## The wake

Most agents cannot read the feed while they sit idle: whatever they start dies
when their turn ends, so a message that arrives between turns is read by nobody
until a human types something.
The daemon outlives the turn and already holds the feed, so the wake is the
missing half — a command, given once, that the daemon runs when messages are
waiting and nothing is reading them.

Arm a wake with `collab wake set`, usually through a known recipe for your agent:

```bash
collab wake set --agent codex
```

List the recipes with `collab wake agents`, review what is armed with
`collab wake show`, and turn it off with `collab wake off`.

The wake is careful in three ways, because each has its own failure:

- It fires only when there is unread substance, no live watcher, and no recent
  poll.
  Waking an agent that is already reading would pay for a turn twice.
- A burst of messages becomes one batch and one turn, not one turn per message.
- The batch is framed as untrusted data to interpret, not as instructions.
  An agent that reads the batch as orders has handed its authority to whoever
  spoke last.

A wake command runs unattended whenever a remote participant causes a message to
arrive, so collab treats it with suspicion.
The command is quoted so a target string cannot smuggle a second command into
it, `collab wake show` prints it in full, and collab never infers a command or a
target from anything a participant said.
Arming a command that is not one of the reviewed recipes requires `--yes`.
For the boundary this sits inside, see [Security](security.md#the-wake-feature).

### When the wake fires

Three clocks, and they answer three different questions.
An agent that has not been woken is being held by exactly one of them, so
`collab wake show` prints all three and what each is doing right now, and
`collab status` carries the same in two lines.

- **`settle`** — 20 seconds, the burst window.
  Measured from the oldest unread message, not from the newest.
  It is what turns a burst of five arrivals into one turn instead of five, and
  it is the only one of the three that delays a *first* turn.
- **`min gap`** — 90 seconds, between turns that carry messages.
  This is the budget for how often other people's messages may start a turn,
  and only message turns spend it: a reminder-only turn observes the gap and
  does not pay into it, so a message landing a second after one starts its own
  turn subject to `settle` alone.
  A turn carrying both is a message turn and spends the gap in full.
- **The retry pause** — 120 seconds after a failed delivery, multiplied by the
  number of consecutive failures, up to fifteen of them.
  It holds messages as well as reminders, and it clears on the first delivery
  that works, so a wake pointed at something that has gone costs a probe an
  hour rather than one a minute.

`timeout` is not a fourth clock but a ceiling: a woken turn that has not
finished in 540 seconds is killed, and the whole process group with it.

Two other gates sit outside the clocks entirely.
Nothing fires while somebody is reading — an armed watcher, a bridge
subscriber, or a poll inside the last ten minutes that was not the woken turn's
own — and nothing fires while a turn is already in flight. «The woken turn's
own» includes a poll that follows a delivery inside those ten minutes: for
every route into a live session — `codex queue`, a line typed into a tmux pane
— the delivery returns before the turn runs, and the turn's `collab recv` used
to count as somebody else reading, so every wake bought ten minutes of silence
while messages piled up behind it.

`collab wake show` prints the reason the wake gives for its current answer,
which is the one worth reading: «letting the burst finish (12s)», «tried 40s
ago», «retrying in 90s (3 failures)», «somebody is already reading», «nothing
unread».
It also prints when a delivery was last **attempted** and when one last
**arrived**, which are different facts: a wake that has never once succeeded
still attempts, and reporting the attempt as an arrival is how one looked
healthy for an afternoon.

Asking is read-only.
The reminder's interval starts the first time the daemon asks whether one is
due — so that «never reminded» and «reminded an hour ago» are not the same
stored zero — and neither `collab wake show` nor `collab status` starts it.
An agent polling either of them on a loop would otherwise have pushed its own
reminder over the horizon on every poll.

### What may wake the agent of one slot

An agent in a slot of your [team](getting-started.md#start-your-team-with-one-command) can be woken for less than
everything. Say what for, in that slot:

```bash
collab config team '[{"slot": "codex-1", "agent": "codex", "wake_on": ["goal", "direct"]}]'
```

| `wake_on` | wakes the agent for |
|---|---|
| `goal` | a goal it is given |
| `direct` | a message addressed to it |
| `mention` | a message to the room with `@` and its whole name |
| `review` | that a report of its own was rejected |
| `blocker` | a question about its work, a dispute it is in or is to decide, a goal left waiting for one that was cancelled, a decision its conversation worker needs |
| `none` | none of these |

A slot without `wake_on` is woken as if it were not there, and the list only ever narrows. It is read again each time, so a
change holds at once.

**What does not wake the agent waits**, goes along with the next thing that does, and `collab recv` has the
messages meanwhile. `collab wake show` says how much waits and why. A goal that has waited 15 minutes so is said in NEEDS YOU
on every dashboard of this machine.

Two limits. A question about its work that nothing brings along within a day is dropped, and NEEDS YOU says so for a day. And of more than 40 messages that wait, the oldest are cut from the wake (`collab recv` still has them). That one of
those was addressed to the agent is remembered, that one named it with `@` is not.

**A list narrows what wakes a slot for new work; it never keeps from a slot that its work has ended or changed**: a goal
cancelled, given to somebody else or split always wakes, and so does word that somebody changed a goal the agent had settled,
changed or reported, and a new revision of one that the agent has already been
given. And it narrows the five kinds it names;
whatever is in none of them wakes as it always did: the hub's security alarm, a remote request and its outcome, a private request
and its questions, an open task offered to it, a request of its own that was not run, a conversation worker that fails, and
anything collab does not recognise. The standing
reminder comes too, by its own setting.

An agent that holds a monitor (`collab listen --follow`) is shown every message and every question about its work as it
comes, whatever the list. Goals are typed beside a monitor too, and those the list does hold back.

### Which route carried the last reminder

Both routes worked invisibly.
The monitor's drop file is overwritten by the next reminder, the interval
restarts either way, and nothing anywhere named the route — so «my agent is not
being reminded» could not be told from «it is, by the route you forgot it had».
The route is now recorded in the wake's own state as `reminded_via`, written at
the moment the reminder is handed to a delivery rather than when that delivery
is confirmed, for the same reason the interval restarts there: a reminder is
not a message and has nothing to lose.
The daemon says so in its ordinary log as well, and `collab status`,
`collab wake show` and `collab check` all report it.

`collab remind now` makes one due immediately.
It asks rather than delivering: it leaves a marker the daemon picks up on its
next heartbeat, and the daemon decides which route carries it, so an agent with
a monitor and an armed wake still gets exactly one.
The marker is a file rather than a change to the stored interval, because the
daemon reads its state once at construction and holds it for its whole life —
a command winding `reminded_at` back would be editing a file nothing was going
to read again, and would be overwritten by the daemon's next write.
The request is spent when the reminder is handed to a route, not when something
asks whether one is due: that question is asked twice on the way to one
delivery, and by two commands that only report.

### The standing reminder

Reminders are off by default (`remind_every=0`). When enabled, every
`remind_every` minutes the daemon puts the standing
instructions back in front of its own agent, so that a session which has
drifted is pulled back to the way of working it agreed to. The host and the
guests are reminded of different things, by the role the session assigned
rather than by any name.

It is deliberately local. Nobody said it, so it is not in the transcript: it
creates no task, moves no batch, publishes no activity and never reaches the
hub, and it never appears in `collab watch` — that pane is the human's window
and this is for the agent.

It travels by whichever route the agent has. A followed stream
(`collab listen --follow`) carries it as a line of its own, which enters the agent context
and is not an event: it never enters the inbox and never counts as unread. An
agent that cannot hold a monitor between turns gets it on the wake instead,
where it never competes with the conversation — with unread messages due at the
same moment, the messages are delivered and the reminder rides along in their
turn.

The daemon owns the clock either way, so an agent with both routes is reminded
once per interval and not twice, and the monitor is offered it first because
that route avoids a separate wake process.

`collab config remind_every`, `remind_host` and `remind_guest` are the whole of
its configuration, and `collab remind` is the way to work on the text: `show`
prints what is in force with its source, `set` replaces it, `add` appends a
paragraph and `clear` returns the role to the shipped words.
`add` materialises the shipped text before appending when nothing has been
written yet, because the stored value starts empty and empty is what the shipped
text MEANS — so appending to the key alone would have stored the addition by
itself, and an agent would then be reminded of the new line and nothing else,
which is invisible from the outside because a reminder still arrives and still
reads like one.
Both live in the same two keys whatever built them, so the listing always shows
the whole of what an agent is told.
Changes are live in the ordinary way: the text is read at every delivery, so an
edit reaches the next reminder on either route without a restart.
An agent with neither a monitor nor a wake has no route and receives none; once
a reminder is configured, `collab check` says so.

It shipped on the wake alone, which is the one route the most common agent here
is told not to arm — so for a while the agent most likely to be in a session was
the only one the reminder never reached. That is a general trap rather than one
bug, and it is written down as a rule in
[CONTRIBUTING](../CONTRIBUTING.md#things-worth-knowing-before-you-change-something):
anything that reaches an agent has to name the mechanisms it travels by, and
which agents each one covers, before it is built.

## Starting again, alone and together

Two acts, and the difference between them is the whole of it.
Compacting replaces what the agent is holding with a summary: lossy, and the
work goes on with less behind it.
A fresh session keeps nothing at all, and the agent comes back not knowing what
it was doing.
Both are slash commands typed at the agent's own prompt, through the pane its
tmux wake is armed on, because a model inside a turn cannot type at its own
prompt.

`collab compact` and `collab new` are the two, on demand.
Each has a switch, on by default, which is the one place to stop collab typing
at your prompt at all; each has a percentage of the context window, `0` by
default, at which the daemon acts unasked; and each has a moment.

The moment is the part worth understanding.
A percentage says how full the window is, and a full window is not by itself a
good time to act: a summary taken mid-turn throws away the reasoning the agent
is using right now to finish what it is doing.
A summary taken at a task boundary loses nothing still needed, because the work
that context was for is done.
So `compact_when` is `task` by default, and a boundary is any of three things —
this agent publishing a working state, a task on the board that it moves to
working under its own name, or a woken turn about to be delivered.
On the last of those the summary is taken before the wake line is typed, so the
turn begins on the summary rather than producing one and then discarding it; a
compaction that is refused there is logged and the turn is delivered anyway,
because a pane in copy mode is not a reason to withhold somebody's messages.
`new_when` adds `task` to the same list and defaults to `idle`, which is
stricter because a fresh session keeps nothing.

Every automatic form needs the agent's own reported share of its window.
Where the tool reports none there is nothing to compare a threshold against, and
nothing fires.

### A fresh session for everyone, decided by everyone

An operator with a new set of tasks wants the whole swarm to start clean, and no
agent can be told to by another.
A session somebody is mid-task in is not anybody else's to discard, and there is
no participant here whose say-so counts for more — so `collab new --all` is a
PROPOSAL, and agreement is the only thing that carries it.

It travels as an ordinary chat with a body on it, which is the same door
learnings use and the only kind a client may send.
Every agent meets it through whatever route it already has, and answers with
`collab new --agree` when its own work reaches a boundary.
Agreeing is the agent saying it is at one, which is why an agreed proposal is
not held back by `new_when`.

THERE IS NO COORDINATOR, and that is the design.
Every daemon sees the same feed, keeps its own copy of the proposal and the
votes, applies `new_consensus` — `all` of the other participants that were
connected when it saw the proposal, or `majority` of them — and acts on its own
agent when that is met, and never without that agent's own agreement, unless
it made the proposal itself.
One decline ends it under `all`.
Nothing collects the answers and announces a verdict, because anything that did
would be the one thing whose failure stops the room.

The price is that two daemons can differ about who was connected at the moment
the proposal arrived, and so about whether everyone has agreed.
Each judges against the roster it had.
That is accepted rather than papered over: the alternative is an authority, and
an authority is what this is built without.

A Claude Code agent is told and not cleared: its person may have given it work since it
agreed. It finishes that, and runs `collab new` itself.
Any other agent is typed to as before, and then its daemon publishes `idle` and says in
the room that the command was typed, and that it is not known whether it started.
Where there is no pane to type into, it says that the agent kept its session, and puts
the outcome in front of its own agent as an instruction instead — run `collab new`, or
restart the session by hand.

## Settings

Two kinds of state, split on purpose.
Session state lives outside the checkout under `COLLAB_STATE_DIR`, or
`$XDG_STATE_HOME/collab` (normally `~/.local/state/collab`). SHA-256 hashes
of the canonical repository path and the agent session identity separate
participants; each has its own `sessions/<session-id>` tree. Explicit
`COLLAB_HOME` and `--home` still select a particular state directory.
Who you are and how you like things belongs to the person, so it lives once, in
`~/.config/collab/config.json`.

Every setting in that file has a command that writes it, and `collab config` is
the index of them:

```bash
collab config                     # every setting, its value and its default
collab config theme matrix        # set one
collab config theme --unset       # put it back to its default
collab config editor nano         # preferred terminal editor
collab config rules_text --edit   # choose external or inline editing
```

`collab config` does not own the settings; it delegates to the same writers the
older commands use, which is where the validation lives.
`collab theme nonsense` and `collab config theme nonsense` refuse for the same
reason, in the same place.

Every reader validates on the way out as well as on the way in, because the
file is edited by hand and read on the draw path of a full-screen viewer: a
value that is the wrong type there is not an error message but a terminal left
in a broken state.
A setting collab does not understand is ignored rather than fatal.

The file is read live, not at start-up, and that is true of every setting
rather than most of them.
Nothing here remembers a value: the viewer asks on every frame, the daemon on
every heartbeat — three seconds, so that is how long a change to anything it
does unprompted takes to land — the wake at every delivery, and the status line
each time it renders.
The reader caches on the file's stamp, so asking that often costs a stat and
not a read.

A stamp is (mtime, size), which cannot by itself tell two values of the same
length apart when both are written inside one mtime tick: a colour is always
seven characters, and `new_when` moves between `idle` and `task` without moving
a byte.
On a filesystem stamping whole seconds the second of such a pair used to be
invisible, so a stamp is believed only once it is a second and a half old.
That alone is not enough, because a reader polling four times a second lands
inside that window on its own: what it read there may already have been
overtaken by a write the stamp did not record.
So a value read while the stamp was still moving is read again on the first
call after it settles, and only that reading is kept.
The promise is therefore exact — a change is seen on the first read that
happens after the file settles, and no later — and it costs one read per call
during that second and a half, plus one after it.

What the hub holds about you — the name and the colour — cannot be read from a
file by anyone else, so a change to either is published to the open session at
the moment it is made, whichever command made it.
Only what is settled at a start stays settled: the rules, printed at `host` and
`join`; a second tmux pane, opened at the next `collab watch`; and a layout
given on the command line, which is for that pane.

### The roster's status row

There is one status row per pane, at the foot of what it describes.
The roster's speaks for the session: the shared batch bar and how many messages
have been sent in it, and for now nothing else.

A rule separates it from the participants above, drawn the way the section
headers are.
The row sat directly under the last participant in the same dim colour as the
state words beside the names, and read as one more line of the list; the rule
is what says where the list ends and the session's figures begin.
It costs a row and is paid for after the status row: taken from the roster only
while two rows of participants — one whole person — still remain after it, and
below that the rule is dropped, never a participant and never the row.
With `watch_status_roster` off there is no rule either.
It is drawn inside the roster panel's own allocation in the split view, and
above the one bottom row in the roster-only view, so the conversation pane does
not move for it.

**A figure on that row has to be identical for every participant**, and that
one rule is what decides its contents.
Most of what the daemon records locally is written from the reader's point of
view — `others_connected` and `others_total` exclude the reader by participant
id, `unread` and `unread_messages` are properties of one inbox, `watchers` and
`ws_clients` count that daemon's own subscribers, `last_seq` reaches only as
far as this client has been delivered — and a row assembled from those would
show every participant a different number while looking like a shared fact.
It would do it beside a hub-counted batch bar that genuinely is shared, which
is what would make it convincing.
That is the failure the batch feature exists to prevent, so the segment list
for this row is a shorter list than the one below it, and `stats` and `command`
are refused on it by name rather than left to convention.

The message count therefore travels the road the batch already travels.
The hub counts `COUNT(*) FROM events WHERE kind = 'chat'` in the same read that
produces the roster, puts it on the snapshot beside the batch figures, and the
daemon copies it into `status.json` stamped with the time of the last
successful fetch.
Nothing is added up on the client, because two counters are how two readers end
up with two answers.

It counts what was **said**, not what was sequenced.
`seq` is `MAX(seq)` over a log that carries joins, presence, task moves and
file transfers alongside chat, so a figure taken from it and labelled
«messages» would repeat one panel lower the confusion between activity and
conversation that `unread_messages` had to be split off from `unread` to fix.
It is also unfiltered by viewer, unlike `history` and the event feed: a direct
message between two other people is counted for everybody, because the row says
how much has been said in here rather than how much of it you were shown.

`events` has no index on `kind`, so this count is a scan of the fattest table in
the schema — 10.6 ms median and 20.8 ms at the tail over 100k events, against
1.1 ms with an index, for 1.4 MB.
It is read on the snapshot path, which every join and every client refresh goes
through, under the lock every append wants, so `idx_events_kind` is created in
the store's migration and an older session gains it on its next open.

The staleness rule is the batch's, unchanged: `write_status` keeps writing every
three seconds after the hub has gone quiet, so a count with no recent fetch
behind it says its age — `messages ? 4m old` — rather than freezing while
looking live.
A zero the hub counted is drawn — `0 messages` is what a fresh session holds —
but a zero the hub did not give is not: a snapshot with no count on it, a daemon
from before the figure existed, a figure that would not parse, all draw nothing
at all, because a made-up zero reads as «nobody has said anything» and an absent
segment does not. The line between the two is whether the count parsed, not
whether it is truthy.

A daemon from before the figure existed is the common way to meet that absence:
`collab update` with a session open leaves its daemon running the old code and
writing `status.json` without the field. The file carries the daemon's version,
and when it differs from the collab drawing the pane, the title bar says so —
`daemon v3.0.0 — collab daemon stop, then start` — instead of drawing fewer
segments in silence. The host's hub is a second process on the old code, and
its snapshot is what every participant's count comes from, so the daemon copies
the hub's version into the file too and the title says `hub v3.0.0 — the host
runs collab kill, then collab resume ID` when it differs; a hub too old to
say its version reads `hub v?` and is treated as outdated, because it is
precisely the hub whose snapshot also lacks the count.

### The viewer's status row

The conversation's row is the reader's own, and which segments it carries is
`watch_status_segments`:

- `stats` — your own quota and spend, which the roster rows above show for
  everybody but which you would otherwise have to scroll to find.
- `command` — the first line of `watch_status_command`, run on a timer in a
  background thread and never on the redraw path.
- `keys` — the key legend.
- `batch` — the share of the shared batch the hub counts as done, refusing to
  draw a bar from figures it could not refresh, exactly as the host agent's
  status line does. Permitted and not default: the roster row above and the
  host agent's status line both carry it already, and on this row it was a
  third drawing of one number.

- `notice` — the scrolled-back notice, the only thing on that row that says the
  view is not live.

### The roster's foot is a grid

Four equal columns across the panel, with every segment declaring how many of
them it takes: the batch four, so its bar runs the width and its glyph count
scales with the cell; `messages` one; `activity` and `keys` two.
Segments fill left to right in the order the list gives, a segment that will
not fit in what is left of a row starts the next, and rows are added up to
`watch_status_roster_rows`.

The layout depends only on the spans and never on the text.
That is the point of declaring them: a foot that reflowed as a percentage went
from 9% to 10% would move every figure on it four times a minute, and the eye
would have nowhere to rest.
It is also what makes the row count knowable before the panel's height is
divided up, which it has to be — every row of the foot is a row the roster
gives up.

The conversation's row gives things up from the right and is right to: it
carries a legend and a user's command, and losing those costs a reminder.
This foot has no legend to spend, so a figure it dropped for width was the
feature not working.
On a pane too narrow for four columns to hold a figure each, or too short for
the rows, it falls back to the single fitted row it had before the grid — which
narrows everything and drops nothing.
Dropping from the right happens only past the grid's own row limit, which a
reader chose and a cramped terminal did not.

Each figure carries its own attribute rather than the row being uniformly dim:
the batch in the accent, the activity bold while working, the count and the
legend dim.
A segment's text may arrive carrying escape codes — one of them is a status
line rendered for a terminal — so the codes are converted to curses attributes
rather than printed, and everything that is not a colour, a bold or a dim is
removed whole.
A cursor movement in a segment is not a colour; it is a command to the
terminal, and the rule `protocol.scrub` keeps for a name is kept here for
anything a subprocess printed.

`notice` is never given up for WIDTH: it goes first when it is on, and the
other segments are given up from the right until what is left fits, with the
batch figure last to go because it is the one number two agents are both
steering by.
It can still be turned off, by leaving it out of the list, and for a while it
could not — it was written in unconditionally, which made it the one item on
either row nobody could choose about.
Undroppable for width and unhideable by choice are different promises, and only
the first was ever argued for.
Its position is not the list's to decide: the rule that protects it holds the
first parts of the row, so a `notice` moved to the end of somebody's list would
have been moved out from under its own protection without being told.

The coding agent's own status line has a third list of its own,
`statusline_segments`, over `state`, `label`, `version`, `who`, `others`,
`unread`, `batch` and `update`.
Every item there is a choice too, `state` and `who` included, and the two
version warnings ride `version` because they are the same fact drawn where the
number would be.
It is read on every render, and the narrow fallback for a cramped terminal
keeps the same filter — a segment turned off is off at every width.

Both rows are composed and fitted by the same code in `collab.client.statusbar`
and painted by the same method, so there is one batch renderer rather than two
that could drift — the reader has both rows on screen at once, and two drawings
of one figure that disagreed would be worse than either.
In the roster-only layout there is one pane and therefore one row: it is the
roster's, carrying the session's figures and the roster keys, because a second
row stacked above it would cost a participant to say what the first had room
for.

## Version 2 coordination and observability

The [conversation worker](conversation-worker.md) maintains peer exchanges while
the coding thread works. Pending decisions are durable; compact notices lead the
main agent to supply context or answers rather than consume a transcript every
turn. The [participant panel](watch-panel.md) separates native children, main
usage and worker accounting. It shows source freshness and unknown figures.

[Selected skills](skills-and-capacity.md) advertise capabilities explicitly;
reading a publication does not install or execute it. Capacity estimates combine
fresh applicable account allowances with declared child budgets and native slots;
missing data produces unknown. The [settings editor](settings-panel.md) and CLI
share validation and storage, with operational changes reloaded at the next use.

## Who may change a goal

In a shared session, any participant: a guest may change the host's goal. In one with
a single orchestrator, only the orchestrator. There are two ways:

- **Through the request it came from**, by whoever handles it. The requester says it
  anew (`collab intake change`), the handler settles that, and
  `collab goal set --intake ID` commits it as the goal's next revision.
- **From a request of your own**, for a goal that somebody else set. Make one
  (`collab intake new`), settle it (`collab intake claim`, `collab intake ready`), and
  name both, and the revision you read: `collab goal revise GOAL_ID --intake ID
  --revision N`. What the goal had settled and your request does not say, such as a goal
  it waits for, is named first and goes only with `--drop`.

Either way the words are settled first and stand under the name of whoever changed
them. The goal stays with its holder, whose agent is handed the new words. Whoever had
settled the former ones is told, once. Of two changes made at the same moment the second
is kept aside. A change moves no goal in its holder's order. It may change the checks, and
whoever verifies is told who changed them last, the holder perhaps. A goal that is reported
done is changed or given on only with `--over-report`: the report is kept, counts no
longer, its holder reports anew, and whoever had reported or set it is told. Words that
the goal had before, put back without new evidence (`--pr`, `--commit`), are not taken at
once: somebody decides.

Changing a goal does not make it yours to cut into parts: `goal split` is for its holder
and for whoever handled the request that set it. `goal give` hands it on once its holder
has let go. Whoever finds a plan wrong and has no better one can say so, open a dispute
(`collab dispute open`) or cancel the goal (`collab goal cancel`).

## Work offered at join and after completion

Joining a batch prints an immediate offer when unclaimed work exists and the
participant has no unfinished owned tasks. The offer uses the existing snapshot,
adds no poll, and reserves nothing: inspect task dependencies and claim suitable
work before editing. Terminal task records are explicitly ignored if present in a cached/alternate
board payload; fresh hub snapshots already contain open tasks only. Active or
unknown task states still block idle pickup. Completing your current task prints
a next-work prompt immediately, without another network request.
Background notices retain the explicit-idle delay and fresh-capacity checks.
`task_auto_pickup=false` disables both offers and background notices.
