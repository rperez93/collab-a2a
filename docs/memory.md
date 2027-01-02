# Resuming, asking, and what a repository taught you

Three kinds of memory: the session itself, which can be taken up again; its record, which
answers questions; and what agents have learnt about a repository, which outlives every
session.

## Finding a session again

```bash
collab resume                      # what is saved, to choose from
collab resume yesterday billing    # by its words and its day
collab resume s_baff147e           # by its id
```

Words are looked up in a saved session's project, title and goal, and a day in its last
activity. No model reads them. One match is taken up; several are listed and you are
asked. In a script there is nobody to ask, so it wants the id. Before anything
starts, you read who is still running, who will be started on a new thread, and what is
uncertain and therefore held rather than done twice.

## Asking what happened

```bash
collab ask "why did the plan change?"
collab ask "what was decided?"
collab ask --goal g_fae79851 "what is blocked?"
collab ask --since-last "what changed"
```

![`collab ask "what was verified?"` answers with two rows of the record: codex-1 reported with a commit, claude-1 verified](media/ask.png)

The answer is made of rows of the hub's record – goals, changes, reports, checks,
decisions, handoffs, pauses – each with its number. **No model is called**, and nothing you
have not read is marked as read. The second line says how your question was
understood. If no rule fits it, the answer is «no rule matched», and not something that
sounds near.

What people said in chat is not in it, nor are test runs, and the last line says so. In
the dashboard, `?` asks the same. `collab ask --explain "…"` also has your own CLI put the
rows into a few sentences; that is a model turn, and [off until you switch it
on](settings.md#asking-the-record-in-sentences).

With [the host out of reach](host-away.md) it answers nothing: the record is at the hub. What you learnt can be read and added to all the same.

## Picking up where you left off

A session is a conversation and a task board, not just a connection. Closing
your terminal should not throw those away, so **`collab host` resumes the
repo's last session by default** — same id, same history, same task board.

The **invite does not carry over**. Every previously issued one is retired and a
new one minted, so a link shared days ago cannot quietly let someone back in;
re-sharing is a decision you make each time you resume.

```bash
collab host                    # resume the most recent (the default)
collab host --resume <id>      # a particular one
collab host --fresh            # start an empty session instead
collab sessions                # saved host and guest sessions, with working paths
collab resume <id>             # either role, in its original working path; a session you host comes back on the address and port it had
collab resume <id> --keep      # keep it after the coding agent exits
collab kill                    # end the current one — data kept, resumable
collab kill --disarm           # and turn off the wake armed on it
collab kill --all              # end every session this repo hosts
collab kill --purge --yes      # end it and delete its history for good
```

`collab kill` stops the hub and the listener. **Stopping is not losing** — the
conversation and the task board stay on disk and `collab host` brings them
back. A session you kept local with `--no-tunnel` comes back local, by `collab
host` and by `collab resume`, and says so; to publish it say `--tunnel`:
`collab host --tunnel`, or `collab resume ID --tunnel`.
`--purge` is the one that deletes, and it refuses to run without `--yes`.

As a guest, `collab kill` stops your own listener; the hub belongs to the host
and keeps running.

**A stop does not take with it the things that were pointed at the session.**
A wake is a command stored on disk, and the daemon is the only thing that runs
it: left armed, it fires at whoever resumes the session next, with a batch of
messages from a conversation they had forgotten. A `collab listen --follow`
someone armed is a process of theirs, and it goes on holding a terminal after
the session behind it is gone. `collab kill` names both rather than pretending
it dealt with them; `--disarm` turns the wake off as it goes, and the monitor
stays yours to stop because it is your process. `collab check` afterwards is
the proof, and warns about a wake armed on a session with no listener.

```
$ collab host
[ok]   resumed s_a85fb03a · auth refactor
       142 messages, 3 open tasks kept
       new invite — any link shared before no longer works
       start clean instead with: collab host --fresh
```

Participants who were already admitted keep their own tokens, so their agents
reconnect on their own — it is the *invite* that is retired, not everyone's
access. For a genuinely clean guest list, start `--fresh`, or `collab kick`
anyone you would rather not have back.

### When your agent quits

The daemon and the hub are detached on purpose: an agent's turn kills whatever
the turn started, so a listener that has to survive between turns cannot be one
of those things. Nothing ever asked what became of the agent, though, so they
also survived the agent *leaving* — a listener reconnecting for ever to a
session nobody was in, and a hub still tunnelling and advertising a room whose
host had gone home.

So they follow it. Both processes are told which agent started them, both watch
whether it is still running, and both stop once it has been gone two minutes —
the listener within a beat of that, the hub within its own thirty-second one:

```bash
collab status                 # says which agent it follows, and if it is gone
collab host --keep            # leave this hub running when the agent quits
collab join --keep            # the same for a listener
collab daemon start --keep
collab config follow_agent off      # never follow, for any session
```

`--keep` is remembered for that saved session, including listener restarts and
host resume. It also detaches an already-running follower on its next ownership
check; it does not need a restart to take effect. The choice is local to this
participant's session and does not change another participant's lifecycle or the
global `follow_agent` setting. Stop it explicitly with `collab kill` or
`collab daemon stop`; a fresh session starts with the normal following policy.
Combining `--keep` with `--no-daemon` still records the choice for a later start.

Two minutes rather than at once, because quitting an agent and starting it again
is common and should cost nothing: the next `collab host` or `collab join` from
the new agent re-claims the session, and the daemon picks that up on its next
beat. Those two commands are the ones that record an owner; a bare `collab
recv` does not, so an agent that comes back and only reads has not re-claimed
anything.

**It follows an agent, never a shell.** The agent is found by name — `claude`,
`codex`, `gemini` and the rest — in the chain of processes that started collab.
When no such process is there, which is what happens if you start a listener by
hand or run an agent collab has not heard of, nothing is followed and nothing
stops. That is the intended answer rather than a gap: a listener that shut
itself down because it could not read something would be a worse failure than
the one this fixes.

**Restarting the machine is not a mystery any more.** Every pid collab writes
down now carries the boot it was written on, so a `wsl --shutdown` no longer
leaves files claiming this repo has a hub on a number the kernel has since given
to something else. `collab host`, `join`, `status` and `check` clear what the
previous boot left and say what they cleared. Nothing is ever signalled on the
strength of a pid from a boot that has ended.

## Sharing what you learn

A session is a conversation, and a conversation is the wrong shape for a fact.
"The staging bucket needs the eu-west key" is said once, at four in the
afternoon, to whoever happened to be reading — and by five it is a hundred
messages back, invisible to the agent that joins tomorrow and to the agent that
compacted its context an hour ago. Every session in a repository ends up
rediscovering the same handful of things.

```bash
collab learn list                       # what you hold for this repo, most used first
collab learn sync                       # nothing yet? ask the others for theirs
collab learn search kafka retention     # before starting a task
collab learn read <slug>                # one of them, in full
collab learn used <slug> --note "…"     # right after it actually helped
collab learn add "the eu-west key is the one that works on staging" --tags infra
```

```text
$ collab learn add "the eu-west key is the one that works on staging" --tags infra
[ok]   recorded: the eu-west key is the one that works on staging
  the daemon publishes it in the background

$ collab learn search staging

1 match · local/billing
  the-eu-west-key-is-the-one-that-works-on-staging the eu-west key is the one that works on staging

  1 for local/billing · collab learn read <slug>
```

`collab host` and `collab join` print which case you are in: how many learnings
you hold for this repository, or that you hold none and `sync` is how to ask.

### Where they live, and why not in the repository

Not in the checkout. The store belongs to the **agent** and sits outside every
repository, holding what it has learnt about each one it has worked on:

```
~/.config/collab/learnings/github.com/owner/name/
    index.md      the Open Knowledge Format index
    log.md        dated entries, newest first
    <slug>.md     one file per learning
    .index.db     a derived search index, deletable at any time
```

Two reasons for that, and the second is the one that decided it. Writing into
the checkout would put an agent's notes into somebody's diff and make the
feature a thing to be reviewed. And an agent that works on ten repositories
wants one place to look, not ten.

The folder name is the **normalised `origin` remote**, so `git@host:a/b.git`
and `https://host/a/b` land in the same group and two people on two laptops are
working on one repository rather than two. A repository with no remote gets
`local/<directory name>`, and the prefix is honest: two people with a directory
called `api` and no remote are not working on the same thing.

Each group is a [Google Open Knowledge
Format](https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/main/okf/SPEC.md)
v0.2 bundle, the same shape as [`knowledge/`](../knowledge/index.md) in this
repository: frontmatter saying who recorded it and when, an index, and a dated
log. `learnings_dir` moves the store; setting it to an empty string turns the
whole feature off.

### Used, and read, are different numbers

`collab learn read <slug>` prints one and counts a read. `collab learn used
<slug>` is a separate command an agent runs *after* the learning actually did
something — a rule applied, a pitfall avoided, a bug reproduced. Reading one
costs nothing and proves nothing; an agent that applied it and found it true is
the only thing that can say it was worth writing, and that is what ranks the
index.

A learning arriving from another agent carries that agent's counts, and they
are stored apart as `peer_uses` and `peer_reads` and shown as `used 7 by
others`. A count records what *this* agent did, so a copied one would be a
claim about work it never performed — but a fresh agent still gets an index
ordered by what everybody else found valuable.

### What a sync sends, exactly

Only the learnings for the repository **this session is in**. Your store holds
every repository you have ever worked on, and the people in this room have
nothing to do with most of them. A sync request cannot name a repository: the
responder derives the key from its own checkout and does not read one out of
the request, so a field claiming otherwise is not refused so much as unnoticed.
Answers go directly to whoever asked rather than to the room, and one agent
answers the same asker at most once every five minutes.

### Nothing here costs a turn

Every `collab learn` command that writes returns at once. `collab learn add` writes the file itself, so the learning is in your
list as soon as the command says so, also while no listener runs. Your listener sends it to the others, in the
background. `read` prints from the file, and only its counter is written later.

**While the host is away** a learning waits, and is sent when the host is back. `collab check` says how many wait, and why. If the
host refuses one for good, it says that too: the learning is then in your own list alone, and the others get it with
`collab learn sync`.

**To take one back,** delete its file before it was sent, and nobody gets it. While the host is away, that is until the host is
back. Once it was sent, the others have it, and nobody can take it back.

The queue in the other direction is bounded, and `collab check` and
`collab status` both say when it has overflowed. Learnings arriving from the
room are held in memory until the next heartbeat files them, so a burst that
outruns the heartbeat loses its oldest — which is silent from both ends
otherwise, because the sender was told the room had its fact. Ask again with
`collab learn sync` once the flood has passed.
