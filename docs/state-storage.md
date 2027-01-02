# Private state for each agent

Collab stores new session state outside the working tree:

```text
${XDG_STATE_HOME:-~/.local/state}/collab/
  repositories/<sha256 of canonical workspace path>/
    agents/<sha256 of agent identity>/
      .collab/
        workspace.json
        current
        agent.lock
        sessions/<collab session id>/
          profile.json
          routes.json
          worker.db
          worker.log
```

The workspace is the Git checkout root, or the current folder when there is no
repository. Resolving symlinks before hashing makes aliases of the same checkout
agree. Different checkouts remain independent, even when they share a remote.

The agent identity is selected in this order: explicit `COLLAB_AGENT_ID`,
`CODEX_THREAD_ID`, `CODEX_SESSION_ID`, `CLAUDE_SESSION_ID`, a recognised agent
process with its start time and boot identity, then the terminal process session
with the same stamp. This survives successive CLI commands without using each
command's transient PID. Display names never determine ownership. An unknown
agent sharing a terminal with another unknown agent, or logical subagents
sharing one host process without distinct thread markers, should receive distinct
`COLLAB_AGENT_ID` values in their environments; Collab cannot infer a host identity that
neither the environment nor the process tree exposes.

`COLLAB_STATE_DIR` overrides the entire storage root. Named profiles created with
`collab agent create` live beside `.collab` inside the current agent's namespace.
The existing session subdirectory separates hub rooms within that participant's
state. Detached listeners and viewers receive the exact `COLLAB_HOME`, and
`workspace.json` preserves the actual working folder for commands and discovery.

`routes.json` records original URL authority, candidates and the local TLS
certificate, with no bearer or invite. Hosted sessions keep a private
`local-tls.key` and public `local-tls.crt` beside `hub.json`, both mode 0600.
Nonregular or oversized records are refused without blocking or replacing them.
A sidecar preserves compatibility for older readers of `profile.json`.

`operations.db` is that participant's outbox (mode 0600): each request as it
was sent, until the hub answered it for good and for a day after, and the
cursor up to which the hub's operation feed has been handed to the station.
That cursor used to be kept in `station-forward.json`; it is taken from there
once, and the field is not read again. The file stays for the briefs and
reports it still holds.

`host-term.json` keeps the highest term a host of this session has proved, that
host's public signing key, and the time and address it was heard from. The term
is never lowered: a host that names a lower one, or none once it is above 1, is
a former one and is sent nothing. A host that claims a higher one without proof
is sent nothing either (see [How a member knows the
host](#how-a-member-knows-the-host)). Without the file, the next host that knows
this participant's token is taken as the session's.

When enabled, `worker.db` holds that participant's worker configuration, cursor,
summary, main-agent context and answers, pending decisions, and durable outgoing
replies. It is separate from the main inbox's read cursor. Model turns use
private temporary directories outside the repository; durable worker state
remains with this agent and session.

`worker.log` records one JSON line per worker attempt: an opaque `attempt` id
(twelve random hex characters, minted when the attempt is reserved), its `phase`
(`reserved`, `launched`, `committed`), its `outcome` (`output`, `no-op`,
`invalid` when the provider's answer failed validation, `failed`, `cancelled`
when the worker was turned off or reconfigured mid-turn, `skipped-local` for a
counted turn that called no model), the trigger as counts by event kind, the
provider and model, tokens and cost where the provider reports them,
`reply_count` and `escalation_count` (the model's escalations, unrouted
deferrals and skill requests together), the exception class of any failure as
`error_class` with the provider failure's `kind` and `decision: true` when it
was put to the main agent, and
the duration. `op` and `try` say which operation it was an attempt at and the how manieth: every retry
of one turn has the same `op`, and the turn's record in the trace has it too. It never holds message text, names or provider output. Lines are
written by a background thread off a bounded queue, so a worker turn never
waits on the disk; code reading the file back in the same process calls
`collab.logcap.flush()` first. While `orchestration_daemon_answers` is `count` or `on`
it also holds `recognised` lines: of so many messages, how many were a question
the listener could have answered with no model (`answerable`, by kind) and why
the others were not (`to_worker`), as counts and never a word of a message;
with `count` nothing is answered. While `orchestration_reasoner` is on it holds `reasoning`
lines too: what a turn came to, its figures, and the kinds of the actions it
proposed with what each was still worth – never a reason or a text. What a
restart has to know of a turn is in `turns.json` beside it (`turns-debate.json` for a debate's summary, with the summary itself until it is sent, and what its model set aside): its reservation,
which findings were asked and which a person was told of, by id.

`collab reasoning` shows all of that, with the budget the hub has left for the
hour. A turn that took more input than its cap stops every later one, because the
allowance for the CLI's own prompt was wrong and the next turn would be sized by
the same one. The stop is a file, `turns-stopped.json`, and lasts across restarts.
`collab reasoning resume` takes it away: it shows that turn's figures and asks for
a one-time code, at a terminal you opened yourself, outside your coding agent and
outside tmux. The listener sees it at its next look, with no restart. What all the reasoning turns of this machine used in
the last hour is one file for the machine, `reasoning-hour.json` beside its turn lock in the state directory: ids, times and
figures ([the ceiling it holds](settings.md#a-debates-summary)). Removing it forgets that hour. Like `daemon.log`, `hub.log` and
`ngrok.log`, it is capped at 10 MB including its rotated `worker.log.1`.

Two private files (0600) in the participant's directory serve the goals given as
Claude Code's own `/goal`. `claude-session.json` holds what the status line was
told: the session's id, the path of its record, and the processes above it.
`native-goals.json` holds, for the last 100 goals, which way each was given, why
not as `/goal`, and the text of those that may still be set. Neither is sent.

The cap is a maximum, not an eventual figure: every write collab makes to a log
rotates first if it would carry the live file past 3 MiB, and refuses — and
counts — a write that could not be made without passing the budget. The live
file, `.1` and a rotation's `.1.tmp` together stay under 9.8 MB. ngrok's output
reaches `ngrok.log` through a collector process (`python -m collab.logpipe`)
that writes under the same cap, holds at most 16 KiB of a line, writes at most
256 KB a second, and ends when ngrok does. The one writer left outside the cap is
a process's own stderr — an interpreter traceback on a crash; warnings and
uncaught thread exceptions are routed through the capped logging — and a watcher
thread in the daemon and the hub, looking once a second, trims it if it ever
matters; for that path alone the overshoot is what arrives within one second.
The shared machine proxy keeps its `proxy/proxy.log`, in the peer registry,
under the same cap and the same watcher.

## Existing sessions and explicit homes

`COLLAB_HOME` and `collab host --home` / `collab join --home` continue to select an
exact directory. A bare `--home` name remains relative to the repository root;
a path containing a separator is relative to the current working directory.
Carry `COLLAB_HOME` into subsequent commands when using an explicit home.

Old `.collab` and `.collab-*` directories are left intact. Collab never copies,
deletes, or automatically adopts their credentials: a directory name or a stale
process ancestry cannot establish ownership for a new agent session. To continue
one, explicitly select its path with `COLLAB_HOME`. Selecting the same explicit
home for two agents intentionally bypasses isolation and should be avoided.

## Session lifecycle

An explicit `--keep` writes a small `sessions/<id>/keep` marker in the selected
participant namespace. It survives listener restarts and saved-session resume;
fresh sessions have no marker. It carries no credentials and is read on each
ownership check, so a running process drops its old owner and stop timer.

## Session memory

`rooms-made.json` (mode 0600) stands beside `hub.db` for a while in a session kept from before 3.0: the names that were used for a room without anybody
having made one. The hub makes them open rooms as it opens the session. The host's next command says which, and removes the file.

The hub's database (`hub.db`) also holds the session's **timeline**. The timeline is one short row for each decision-bearing event:
- a goal set, revised, cancelled, reported, verified or released;
- a progress stage that changed, and every ending;
- a pause;
- a launch or wake and how it ended;
- a request made ready;
- a task handed off.

**What a row holds.** Each row holds only pointers and short fields: ids, states, and a goal's committed objective or a task's title cut to 200 characters. It never holds a request's own words, its questions or its answers.

**Who can read it.** A row is shown only to whoever may read the event it came from, checked at the time of reading. Removal from a private room therefore takes effect immediately.

**Size and limits.**
- A row takes about 170 bytes with its index.
- At 50,000 rows the timeline stops growing and says how far its record goes. It never discards older rows.

**Summaries.** Summaries of the timeline are a cache. They may be deleted at any time and are rebuilt identically.

**Deletion.** Both the timeline and its summaries live in the session's database, and `collab kill --purge` removes them with it.

## Which host may write a session

`hub.db` holds one row that says which **term** the file belongs to and whether
it may be written: `active`, or one of the states a planned handoff moves a file
through – `frozen` and `relinquished` on the old host, `standby` on the new one.
Every session is `active` under term 1 until it is first handed over.

The rule is that a file which is not `active` takes no write. It is held twice:

- The hub answers every request that could change the session – `POST`, `PUT`,
  `PATCH`, `DELETE` – with **503** and `"error": "not_authority"`, before it
  reads a token. A frozen host adds `Retry-After: 5`. A queued operation is
  kept by its sender on any 5xx, so work waits for whoever holds the session
  next. Reads are served: a session being handed over can still be watched.
- A trigger on every table refuses the insert, update or delete itself. That
  covers what no route sees – background jobs, a write already running when
  the file froze, a script with `sqlite3` – and tables added later, which are
  found from the database and fenced when the file is opened.

The row guards itself: a term never goes down, `relinquished` is never left,
and the row cannot be deleted. `GET /ext/collab/v1/identity` reports the term;
each participant remembers the highest one proved to it in its `host-term.json`.
A session from before this opens as term 1, `active`, and an older collab that
opens a newer file is refused nothing while the row says `active`.

Someone with the file and `sqlite3` can drop a trigger. This is a fence
against collab's own code and against a host that has not noticed it was
replaced, not against the machine's owner.

**A host that comes back** asks before it publishes anything. If the file says
`relinquished`, or if the address its standby published now proves a later term,
no hub and no tunnel are started, and that machine becomes a member of the
session with the token it always had. This is checked however the hub is
started: by `collab host --resume`, or by the daemon that revives it.

- A `relinquished` host whose successor has not been heard from does start,
  because the new host may still need to fetch the grant. It takes no writes,
  and it ends by itself once the new host serves.
- A `frozen` file with no hub running is a handoff that was never finished. The
  host holds the session again and members are told.
- A disk put back from a backup made before the handoff says `active`. Its hub
  asks the standby's address before it starts and goes on asking while it runs:
  every 5 to 15 seconds while nobody answers there, and every 5 minutes while
  the standby says it is still waiting. Once the new host proves that it holds the session,
  the old hub takes no more writes, records that in its file and ends.
- What it still had to send as a member goes to the new host again as it is, and not as proposals. An edit to
  a goal that has moved on since is then kept aside like anybody's.

### Before you start a host from a backup

> **Do not bring a restored host up while its successor cannot be reached.** If the session was handed to another machine
> after the backup was made, the restored host does not know of it. It serves, it answers «stored», and once it hears of its
> successor **what it accepted stays there**, and the session may never have it. Only some of those who wrote are told.

**Members who were in the session before may not get what is said after it,** also where the session never moved. The host counts its messages, and one started from a backup counts on from where the
backup stood. A new message then has a number under which a member's machine keeps an older one already. That machine takes it for a repetition and drops it, and nobody is told: not the
member, not whoever wrote. It goes on until the numbers have passed the highest that this member had. Whoever joins for the first time afterwards is not hit.

**A change to a request can be lost the same way.** Each change gives a request the next revision number, and an agent keeps which one it has been told of. If a request was changed after the backup was made, and is changed again at the restored
host, it gets the same number again: an agent that was told of the first change is not told of the second. The change after that is told. A handoff does not do this, since a copy without the last change cannot take a session over.

**What to do:** go on in a new session. `collab host --fresh` begins an empty one; send everybody its link. The old session stays on the host's disk, but its conversation and its board are not in
the new one. No command gives an old session a new count.

**If the session had moved to another machine:** after a handoff, bringing the old host back from its backup looks like the natural thing to do, and a successor that does not
answer may be a closed laptop. Open that one first. Then:

- **What the restored host accepted stays in its own file.** When it hears of its successor it takes nothing more, and then writes a
  list of what it took and may alone hold: `held-here-only.json`, in the session's folder, with who wrote, what kind, its id and
  when. Not the words themselves; they are in `hub.db` beside it. It says «may»: some of it can be in the session all the same,
  and this host cannot know.
- **You are told, on that machine.** `collab status` there (with `--json`: `held_here`), and NEEDS YOU on its dashboard, say how many writes, by whom and where the
  list is, until you delete the file: «4 writes by ann, bob that may be held here only, taken after the session may have moved ·
  `collab held` shows them; ask them, then delete PATH».
- **Whoever is connected when it ends is told of their own requests**: goals, private requests, launches and
  the rest that a person or an agent asks for by a command, the first 2,000 of each member. Their listener says once which «may not be in the session», and `collab again
  REQUEST-ID` sends one as it was. Where the session has it already, nothing is done twice. Nothing is sent again by itself.
- **What their machines had said by themselves is not marked and not named**: that a goal arrived, review findings and their questions, who reviews,
  recovery attempts and entries of the reasoning budget. A goal's progress and a debate put to somebody are named even where the machine
  sent them, since a person's command makes the same request.
- **Their own messages and comments they get back whole**, below. **Of files that they wrote, and tasks and projects that they changed, they
  are told how many**, and between which times: not which, since their machines keep no record of those. A file that somebody only fetched is not counted; a task that somebody claimed
  is, whoever's it was. Look at the conversation and the board first, and send only what is missing. What did arrive would be there twice.
  This is said by `collab listen`, or typed by the wake into the session that is open. A wake that runs a new agent each time, or a command of
  your own, is not given it: `collab status` says then that a notice waits for `collab listen`. One host is heard three times in a day; a
  fourth count from it is dropped and shown nowhere, while the requests that come with it are marked and named all the same.
- **All others who wrote are told nothing.** That is everybody who was not connected in that moment, or whose listener or whose host
  is older than this. Nor is anybody told of a new room, a new name, a shared skill or a join; those are in the host's list alone.
  A host that was closed before it heard of its successor tells nobody at its next start.
- **Nor is whoever was in the session before, where the host was restored without `host-signing.json`**, as on a new machine from the
  database alone. It makes a new key, which their machines have not seen proved. What it says as it ends changes nothing there, though they
  were connected.
- **Ask those who were not told** whether the session has what they wrote. `collab held`, below, shows it to you.
- **When the list comes.** A host that was closed before it heard of the new one writes it when it is next started; one that took
  nothing writes none. If the disk is full there is only a line in `hub.log`, and the list is tried again at the next start.
- **It ends by itself only if it can hear of its successor.** It asks at the address that its standby had published: every 5 to 15
  seconds, or every 5 minutes where the standby last said that it was still waiting.
- **A backup older than that address knows of no successor, and nothing ends it.** The same holds where the session has since moved
  on to a third machine: the backup asks the second one, where nothing serves any more.
- **Members who have met the new host refuse the old one.** One who has not cannot tell them apart.

#### Your own words, given back

Whoever is connected as the restored host lets go is told how many of their messages and comments it had taken. Then it gives them back,
whole, each to its author alone, in turns and for as long as its last two seconds allow: in a small session that is all of them, with a
hundred members who wrote much it is little or nothing. What did not come is in the count.

Each author's machine looks whether it finds the words in the session. Its agent or its person is then told once, whatever came of that,
and after ten seconds also where the session could not be asked: «2 messages that a former host of this session names as yours … may not be
in the session». That is never less than collab 2.5 says.

```bash
collab again                   # reads them, whole, fifty at a time; and lists the requests that may be missing
collab again --all             # every one of them at once
```

- **Look at the conversation and the board first.** What did arrive would be there twice.
- **Collab sends none of them again.** What is missing and still wanted you say again with `collab send`, and choose to whom and where. An
  agent does not do that by itself: it shows its person the list, and says again what they tell it to.
- **Why collab does not.** A message has no identity that two hosts share, and a room has only its name. Whether the session has «this message»
  is a guess by the words, the place and the thread. A wrong guess here changes a few words in a notice; one that also sent would say things
  twice, or say what was private in an open room.
- **All of them are listed, for 30 days**, found in the session or not, each with that beside it: when it was taken, in which room and
  whether that was private, to whom by name and id, in which thread, and how long it had waited on your machine before. After that they are
  taken out of the file as well, by your listener or by the next `collab again`.
- **That they are yours is the old host's word.** Its database can have been changed. What you do not know as yours, do not say again.
- **The session's host is asked once**, and only one that has the session since later than the old host. It is looked for in what you may
  read there now, one for one, for twenty seconds at the most; where that was not all of it, the list says so.
- At most 1,000 of them and 2,000,000 characters are kept. What was over is in the count, and in the list of the old host.

**Whoever was not connected in that moment is given nothing.** Their words are on the restored machine, and there its person can read them:

```bash
collab held                    # what is held, by whom, with the first words, and who has left the session
collab held show 812           # the whole of one
```

- **It only reads.** It sends nothing, and it changes and deletes nothing of what is held. SQLite may leave its own two files beside `hub.db`. Ask the author, or pass on what you read.
- What others said to each other, in a direct message or in a private room that you are not in, is shown by `show` only at a
  terminal with no coding agent above it. That is a convention against accidents and no proof of a person: an agent in a tmux pane of its
  own passes, and whoever can read this machine's files can open `hub.db`. An agent that runs it otherwise is told that something is there.
- **Files that somebody else could have written are refused**, with the reason: the session's folder, the list, `hub.db` and what
  lies beside it must be yours, and writable by nobody else. Where the state directory is open to you alone, as collab keeps it, nobody
  else comes to them.

**What is not given back whole**, and what to do:

| Taken by the restored host | What there is | What to do |
|---|---|---|
| a request (`op_…`) | its id and kind, told to its author | `collab again REQUEST-ID` |
| a task or a project that somebody proposed | a count for its author; title and description in `collab held show` | look at the board; propose it again |
| a claim, a report, a check, a release | a count; the list names the task | look at the board: it says what stands there now |
| a file | a count; the list names it | whoever shared it shares it again, with `collab file send` |
| a new room, a name, a join, a shared skill, a key | the list alone | do it again where it is still wanted |

A command by which the restored machine's person sends the words to authors who were not connected is the next step, and is not built.

**To check whether it became a member**, on that machine:

```bash
collab status --json
```

It starts nothing. `"is_host": false`, with the new host's address as `"url"`, says that it is a member now. `"is_host": true`, with its
own address, says that it still takes itself for the host. Two other commands say the same once it has let go, and what this machine
may alone hold: `collab sessions` calls the session «guest», with «this machine no longer hosts it; its host is at ADDRESS», and
`collab url` prints no link but «this machine no longer hosts the session; its host is at ADDRESS, and only that one has a link», and
exits 1. The plain `collab status` shows the new address and never says «host» or «member». And do not try it with
`collab host --resume`, which starts the host if nothing has replaced it.

**Where nothing ends it, nothing on that machine tells you**: `"is_host"` stays `true`, the hub goes on answering, and there is no list,
because the host never learns that it should write one. If you know that
somebody else hosts the session now, stop this one yourself with `collab kill`, and ask its host for a fresh link to join by.

### How a member knows the host

The hub has a signing key in `host-signing.json`, beside the database and never
in it. A member's machine asks for proof with a fresh random number, before its
token leaves:

- **The first time**, the hub shows that it knows this member's token, without
  sending it: an HMAC over the number, the session, the term and its public
  signing key. The member then keeps that term and key.
- **When the term has gone up**, only a chain of grants is believed. Each grant
  is signed by the host before and names the key of the host after. The last
  host also signs the member's number, so a copied chain is worth nothing.

**What this does not stop:**

- **A copy, at a first contact.** Whoever holds a copy of the session has the
  hashes the first proof is made from. A member who has never met a host could
  believe them; one who has, cannot be made to.
- **A relay** that passes the question to the real hub and hands back its
  answer, at an address the member already has for the session. What the signature
  shows is that whoever answers could get the real host to answer for it in that
  moment, and no more. A machine that has taken the host's plain `http://` address,
  and can still reach the host where it is now, passes that one question on, is
  believed, and is then sent the member's token and words. Keeping one out
  is the work of TLS: at the `https://` entrance it gets nothing, and a member that knows the entrance goes nowhere else on that network. At a new address, by a fresh link, it gets nothing: the
  host also signs the `https://` address it is published at, and a member that
  comes back sends its token only there ([security](security.md)).
- **Term 1, elsewhere than at a plain address.** Every session starts there, and
  older hubs prove nothing. At a plain `http://` address on a network a member that
  keeps its host's key asks for the signature at term 1 too, and sends nothing
  without it. At an `https://` address and on this machine it does not ask: there a hub at
  term 1 is served without proof. Somebody who answers there in its place is sent
  a member's token, and can tell a standby that it is not the standby any more:
  the standby then stops keeping its address open, deletes neither copy nor key,
  and starts again with `collab standby serve`. That another machine was given
  the session is believed only with the host's signature.

## Resume a saved session

`collab sessions` lists saved host **and guest** sessions in the selected
participant namespace, including the original working path and current/most-recent markers. It does not scan
another participant's state or expose credentials. To select your own saved
state from a different workspace or a new coding-agent thread, pass the exact
state folder you previously recorded:

```bash
collab sessions --home /path/to/your/state --json
collab resume s_example --home /path/to/your/state
```

Resume runs in the directory where this session was hosted or joined, including
subdirectories. The calling shell stays where it is. Older records fall back to
the saved workspace root; a missing directory produces an error before changing
the session. Restore that directory before retrying.

A guest resumes using its existing participant identity and bearer token; the
host must still be reachable and accept that token. There is no new join or
hosting fallback. A stopped hosted session restarts with its conversation and
tasks intact and rotates its invite; a running hosted session reconnects without
rotating it. A hosted session that was kept local comes back local; `--no-tunnel` and
`--tunnel` change that when it is restarted, and
`--no-daemon` resumes without starting a listener. `--keep` makes the saved
session survive the coding agent exiting; an existing keep marker remains in
effect on later resumes. A live foreign agent or shell owner cannot be taken
over by `--keep`. An unknown ID fails rather
than selecting another session. Stop an active different session before resuming.

After resume, carry the same `COLLAB_HOME` for subsequent commands and run
`collab check`; arm the wake/monitor for the current coding-agent thread as
instructed by the join skill.

## Finding a session from a new terminal

A participant's state sits under an agent key, so a new terminal – with a new
key – cannot see the session it opened an hour ago. Each repository therefore
has a private index, `index.json` beside its `agents/` directory (0600),
written when a participant's daemon starts, when a guest joins and when the
station enrols a slot. Sessions from before the index are found by a bounded
scan of the agent homes. Only this OS user's state is read: a folder or a
record that belongs to another user, or is a symlink, is refused. A bare `collab` says
what it refused and why, and other commands stop where the session's own folder is
somebody else's.

Collab makes its folders for their owner alone (0700) whatever the umask is, and
closes those from before 2.5.1: `~/.local/state/collab`, `~/.config/collab`, and in
`repositories` the folder of a repository down to a session's. Under Ubuntu's umask 0002
they could be written by the group, and a session in them was not found. The next command
closes the two and says so. Where that cannot be done, because the disk knows no modes, a
folder that others may write to is refused. **No folder that you made is changed**: one that
`COLLAB_STATE_DIR` or `COLLAB_CONFIG` names, or that lies in it, keeps its mode, and so does what a
link leads to; look after those yourself. The one exception is a session's own folder, `COLLAB_HOME` too, which has
always been closed.

Each file in those folders is 0600 by its own mode as well; [what is closed, and what is not](security.md#local-file-permissions).
Files from before are closed once for a home, which leaves the mark `.files-closed` there; in a folder that you
named, only what lies in a session of collab's. A hub and a listener that start look through their session's folder
once more, since those of 2.x may have gone on writing after an update. **In a folder that you named with `COLLAB_CONFIG` or `COLLAB_STATE_DIR`
five files keep your umask's mode**, so that a second user who names the same folder can use them too:
`config.json.lock`, `first-run.json`, `update-check.json`, `statusline-hang.log` and `reasoning-turn.lock`. They hold no message,
no token and no key.

Two sessions that both fit are shown as two; nothing picks between
them for you.

## The station

One process per OS user, machine and session – `python -m collab.station_main
<session>` – is the only thing that starts an agent CLI for a team slot. It
lives in a private directory beside the machine's peer registry
(`stations/<session>/` under the global config directory, 0700, owner-checked):

| File | What it holds |
|---|---|
| `station.lock` | the exclusion: a second station for the same session exits |
| `station.json` | its pid as a process stamp, its socket and its build |
| `station.sock` | the local control socket, 0600; only this OS user is served, checked on every connection |
| `journal/dispatch.db` | every launch and wake it was asked for, reserved before any effect |
| `slots.json` | which slot holds which participant, its window and its process stamp |

A request is one JSON line each way, bounded in size and in time. The same
request again returns what was recorded and starts nothing; a launch
interrupted between opening the window and recording it is reported as
«uncertain» and reconciled against the window's own marks, never started a
second time. A launched agent gets a state home of its own, joins through the
session's local route, and has its conversation worker bound to its own CLI.
Its environment carries its own identity and nothing inherited from whoever
asked. Stopping the station closes only what it opened; an agent that was
already running and took its slot is left alone. Idle, it uses no measurable
CPU and about 22 MB.

## A standby's copy

Another member's machine can keep an up-to-date copy of a session's file, and the host can hand the session over to it (see [Handing the session over](#handing-the-session-over)). If the host is lost without having done that, the standby cannot take over: its copy is then only a copy. While the standby's listener runs, it brings the copy up to date by itself; `collab standby sync` does it at once. Each copy makes the host write its whole session file once more, however little changed, so rounds are at least a minute apart, and further for a large file, at most 256 KiB/s on average: about every seven minutes for 100 MB, every 35 for 543 MB. Where nothing happened in the session, none is made for six hours.

A session has at most one standby.

- **Enrolment.** The standby's owner offers their machine, which makes two keys: one seals the copy, the other is the one it would sign as the session's host with. The host's human then approves exactly that member, machine and pair of keys with the strong gesture. The approval window lists what the copy contains. A system event tells the whole session before anything is sent.
- **The commands.** On the standby's machine, `collab standby offer`; then on the host's, `collab standby approve NAME`; then on the standby's again, `collab standby sync`. `collab standby status` works for every member. `collab standby remove` ends it, and the address with it. On the standby's machine `collab kill` and `collab agent delete` are refused while a host still counts on a copy kept in that agent's folder – whichever session it belongs to; end the standby first – and `collab kill` also when that host does not answer, since the copy may then be the last one; `collab kill --purge --yes` deletes it all the same. Ending a session hosted in the same folder keeps the folder while a copy is in it.
- **How `sync` ends, for a script.** It goes on to a handoff only after 0.

  | status | what it means |
  |---|---|
  | 0 | The copy is up to date. A shared file that the host itself no longer has, or not whole, is not in it, and `sync` names it: no round brings it, and a handoff goes ahead without it |
  | 75 | «try again»: the same line works later. Another round is under way, the host is busy, the time was over, or a shared file is still to come |
  | 1 | Running it again is not enough; it says what to do. One case is a shared file that is damaged on the host or cannot be read there, and no handoff is possible while that is so. [What to do](handoff.md#a-shared-file-that-stands-in-the-way) |

  A script goes by the status, or with `--json` by `owed_files`, and not by `state`: that says `incomplete` also where only files are missing that the
  host no longer has, while the host calls the same copy `ready`. Give the waiting after a 75 a limit of its own. A listener's round is ended after 630 seconds, but a `sync` that somebody has stopped (Ctrl-Z) holds
  its place until it goes on or is ended. Where the other round was a handoff, this machine is the host afterwards, and `sync` ends with 1.
- **What the copy contains.** The whole file:
  - every message, private rooms and direct conversations included;
  - requests while they are being refined;
  - approvals still waiting, with the receiving machine's command line and folder;
  - goals, tasks and decisions;
  - the shared files the session still keeps, copied beside it.

  Members' tokens and invites are in it as hashes only. The host's own token and its tunnel's credentials are not in it.
- **Private rooms.** A copy cannot leave them out. With `replicate_private_rooms: false` in the session's policy nothing is sent at all, and the standby's status is `excluded`.
- **On the way.** The file travels in blocks of 64 KiB, and only those that changed are sent again. They are encrypted between the two machines, so a tunnel's provider can neither read them nor put in its own. Each side shows one fingerprint for the other's two keys; compare them once.
- **On the standby.** The copy is `standby/replica.db` in that session's directory. It takes the place of the previous one only when every block matches, SQLite finds it sound, and it is marked as a file that may not be written.
- **How far behind.** A message counts as stored when the host has it; nobody waits for the standby. `GET /ext/collab/v1/replica` says how many events the copy is behind, and one of these states:

| State | Meaning |
|---|---|
| `empty` | Enrolled; no copy yet |
| `ready` | Whole, and nothing has happened since |
| `behind` | Whole as of a while ago |
| `incomplete` | Shared files that the host still has are missing from it |
| `excluded` | The policy keeps private rooms on the host |
| `removed` | The member has left the session |

- **Its address, ahead of time.** `collab standby serve` on the standby's machine keeps open the address it would serve the session at: a reserved ngrok domain, or an `https://` address its owner already leads there. The host asks that address from outside and only then tells the members, for at most a day at a time; the standby renews it four times a day. A listener on that machine keeps it running, after a restart too, until it is stopped with `collab standby serve`'s own option or the standby is removed.
- **What the address grants.** Nothing. Until the session is handed over it answers 503 to everything but the question of whose machine it is. A member's daemon tries it last, after every other address has failed, and sends its token there only if that host proves a later term (see [How a member knows the host](#how-a-member-knows-the-host)). A member who has been away for longer than the address holds needs a fresh link.
- **Ending it.** The host or the standby can end it at any time, without a gesture, and the session is told. What was already copied stays on that machine; collab cannot delete it from there.

The host's own signing key is `host-signing.json` beside the database, readable by its owner alone. It is never in the database, so no copy carries it. Do not delete it: members recognise the host by it. Where it is gone, the host makes a new one as it starts and says so, and every member at a plain `http://` address on a network refuses it until that member's person deletes `host-term.json` ([what to do](troubleshooting.md)).

On the host, the enrolment and the last snapshot are in `replica/` in the session's directory. The snapshot needs as much free disk as the session's file.

## Handing the session over

`collab handoff NAME`, on the host's machine, moves the session to its standby. Both machines must be on and reach each other. The standby must hold a copy (`collab standby sync`) and keep its address open (`collab standby serve`).
Run `collab standby sync` there first, and hand over only after it has ended with 0: what stands in the way is then said before the session is frozen.

1. **Check.** The hub asks the standby's address, and checks that its copy lacks no shared file the host still has. Anything missing is said, and nothing has changed.
2. **Approve.** The host's human approves it with the strong gesture. The window names the members who will need a fresh link: those on an older collab, and those whose listener is not connected at that moment. A member keeps the key of its host once that host has served it, and has nothing to check a new one by before: one that joined or was started in those very seconds may stay behind. It joins again under its own name, with a link from the new host (`collab url` there).
3. **Freeze.** Nothing more is accepted. Approvals not used yet, and the requests waiting for one, are ended; they have to be asked for again at the new host. Used ones stay used.
4. **Last round.** The standby copies what is still missing. Where a shared file is damaged on the host or cannot be read there, the host gives the handoff up as soon as the standby has copied the rest, tells the session, and names the file and the way out to its person. Files that the host itself has lost do not come along: `collab handoff` says how many before it asks for the approval, as of the standby's last sync, and where more have gone since then the host gives it up as well.
5. **Hand over.** The old host gives up the session and hands over one signed grant, in one write.
6. **Serve.** The standby's machine becomes the host, under the next term. Listeners look for the session again and find it at the address they were told. The old host becomes a member and ends its own hub and tunnel. A standby that kept its address open with `--url` has no tunnel of collab's: the session is on record there as kept local, `collab host` and `collab resume` start none for it, and the address its owner leads there works for as long as it leads to the hub's port. `--tunnel` starts one.

**What a crash does:**

| When | What happens |
|---|---|
| Before the freeze | Nothing has changed |
| Frozen, not handed over | The old host holds the session again: after 2 minutes without progress, or when its hub starts. Members are told. Ended approvals stay ended |
| Handed over, and the grant did not arrive | Nobody can write until the old host is back; it hands over the same grant. If its disk is lost, the session cannot continue |
| The standby has the grant | It finishes by itself when it is next started, without the old host |

**Never copy a standby's state directory to another machine**, and do not run a clone of that machine beside it. The grant goes to one machine: the first that asks. If that is the clone, the clone gets the session and the real standby is refused. A clone made before that and asking second is refused. A clone made afterwards holds everything the new host holds; if both run, there are two hosts under one term, and nobody can tell them apart.

**In the first minute after it** each listener asks the new host to prove itself about twenty times, and each message or command once. The hub answers a member 300 of those
a minute from one address, and 1,500 for all members at one address. Listeners alone: seventy-five at one address – one computer, or one office – are all answered, and the
seventy-sixth is not. Where each also sends a message every five seconds it is forty-six by the same count; twenty real listeners were tried so, and none of 220 messages was refused. A command that is not answered waits for its turn, for about a minute at the most, and says so; a listener comes back by
itself. **It is the host that has to be updated for this.** A 2.5.0 host answers 60 a minute for the whole address: with eight
listeners there, 85 of 96 messages of that minute were refused to members of 2.5.0. Members of this version wait for their turn there and are slower: one that sent 70 messages one after the
other at a plain address took 67 seconds, where a host of this version took them in 21. **At a plain `http://` address on a network** this is so in any minute, not only after a handoff: each command asks there. Members on 2.5.0 at a newer host are served like the others; a command of theirs can wait up to
ten seconds where it used to go on at once, and only when a count is used up.

**Afterwards.** The new host has its own link (`collab url` there); links shared before no longer work. The new host's human enrols an approval key of their own before approving anything as the host.
