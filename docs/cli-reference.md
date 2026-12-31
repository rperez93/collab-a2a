# CLI reference

Generated from the command parser by `scripts/gen-cli-reference.py`. Existing commands remain available; `collab config --tui` adds the interactive editor.

## Commands

- [help](#help)
- [start](#start)
- [bring](#bring)
- [host](#host)
- [kill](#kill)
- [sessions](#sessions)
- [resume](#resume)
- [lock](#lock)
- [join](#join)
- [send](#send)
- [learn](#learn)
- [listen](#listen)
- [recv](#recv)
- [who](#who)
- [rooms](#rooms)
- [task](#task)
- [project](#project)
- [batch](#batch)
- [remote](#remote)
- [wake](#wake)
- [remind](#remind)
- [logs](#logs)
- [mode](#mode)
- [goal](#goal)
- [pause](#pause)
- [unpause](#unpause)
- [again](#again)
- [ask](#ask)
- [who-can](#who-can)
- [inquire](#inquire)
- [reasoning](#reasoning)
- [held](#held)
- [dispute](#dispute)
- [decide](#decide)
- [thread](#thread)
- [standby](#standby)
- [handoff](#handoff)
- [remote-launch](#remote-launch)
- [intake](#intake)
- [feedback](#feedback)
- [issue](#issue)
- [compact](#compact)
- [new](#new)
- [check](#check)
- [working](#working)
- [idle](#idle)
- [activity](#activity)
- [dashboard](#dashboard)
- [panel](#panel)
- [layout](#layout)
- [scene](#scene)
- [stats](#stats)
- [rules](#rules)
- [discover](#discover)
- [update](#update)
- [watch](#watch)
- [demo](#demo)
- [file](#file)
- [status](#status)
- [url](#url)
- [kick](#kick)
- [name](#name)
- [theme](#theme)
- [agent](#agent)
- [whoami](#whoami)
- [config](#config)
- [color](#color)
- [fold](#fold)
- [worker](#worker)
- [daemon](#daemon)
- [capacity](#capacity)
- [consent](#consent)
- [skills](#skills)
- [statusline](#statusline)

## help

```text
usage: collab help [-h]

options:
  -h, --help  show this help message and exit
```

## start

```text
usage: collab start [-h] [--bring BRIEF] [--slot SLOT]
                    [--agent {claude-code,codex,antigravity,gemini,opencode,cursor,copilot,goose,amp}]
                    [--request OP_ID] [--no-tunnel]
                    [--terminal {auto,tmux,none}]

options:
  -h, --help            show this help message and exit
  --bring BRIEF         also bring in one more agent, with this brief
  --slot SLOT           which team slot --bring fills
  --agent {claude-code,codex,antigravity,gemini,opencode,cursor,copilot,goose,amp}
                        which kind of agent --bring starts when no slot is
                        named
  --request OP_ID       repeat an earlier --bring: the same id starts nothing
                        twice
  --no-tunnel           keep a new session on this machine
  --terminal {auto,tmux,none}
                        terminal to open agent windows in: auto detects a
                        verified tmux pane; tmux insists on one and stops with
                        the reason if it cannot be proven; none keeps
                        everything in this terminal
```

## bring

```text
usage: collab bring [-h] [--wake NAME] [--to NAME] [--on NAME]
                    [--take-back OP_ID] [--slot SLOT]
                    [--agent {claude-code,codex,antigravity,gemini,opencode,cursor,copilot,goose,amp}]
                    [--request OP_ID] [--session SESSION]
                    [text ...]

positional arguments:
  text                  the brief: what to do and what to report

options:
  -h, --help            show this help message and exit
  --wake NAME           wake a participant who is already in the session
  --to NAME             give the brief to a participant already here
  --on NAME             ask for the new agent on the machine of this member,
                        if its owner lets others: it starts there, from their
                        settings and on their accounts, and nothing starts
                        here. Leaves by 0 when it has joined, 3 while that
                        owner's yes is still waited for, 1 for any other end
  --take-back OP_ID     end a request made with --on that still waits there: a
                        yes that comes later starts nothing
  --slot SLOT           which team slot the new agent fills
  --agent {claude-code,codex,antigravity,gemini,opencode,cursor,copilot,goose,amp}
                        which kind of agent to start when no slot is named
  --request OP_ID       repeat an earlier request: the same id starts nothing
                        twice
  --session SESSION     act on this session id instead of the current one
```

## host

```text
usage: collab host [-h] [--name NAME] [--port PORT] [--bind BIND]
                   [--focus FOCUS] [--home FOLDER] [--title TITLE]
                   [--domain DOMAIN] [--no-tunnel]
                   [--tunnel [{own,proxy,auto}]] [--primary] [--no-daemon]
                   [--keep] [--no-update-check] [--update] [--fresh]
                   [--resume [SESSION_ID]]

options:
  -h, --help            show this help message and exit
  --name NAME           your display name (default: your global collab name)
  --port PORT           port to bind; 0 for any free one (default: the one
                        that the session had, or a free one)
  --bind BIND           interface to bind; 0.0.0.0 exposes it on your LAN,
                        unencrypted over an http:// link (default: the one
                        that the session had, or 127.0.0.1)
  --focus FOCUS         what you are working on, shown to others
  --home FOLDER         explicit state folder (default: private external
                        repo/agent namespace)
  --title TITLE         a name for the session, shown to everyone
  --domain DOMAIN       a reserved ngrok domain, so the URL survives a tunnel
                        restart
  --no-tunnel           keep it local: no public address, now and whenever it
                        is resumed, until --tunnel
  --tunnel [{own,proxy,auto}]
                        publish a session that was kept local; with a word:
                        use a per-session tunnel, the shared proxy, or the
                        proxy setting
  --primary             through the shared proxy, make this the session bare-
                        domain links reach (implies --tunnel proxy; refused if
                        another session already is)
  --no-daemon           do not start listening
  --keep                leave it running when this agent quits
  --no-update-check     do not check for a newer collab first
  --update              install a newer collab without asking, if there is one
                        (never a new major version)
  --fresh               start an empty session instead of resuming this repo's
                        last one
  --resume [SESSION_ID]
                        resume a previous session (the most recent by default)
```

## kill

```text
usage: collab kill [-h] [--disarm] [--all] [--purge] [--yes] [session_id]

positional arguments:
  session_id  which session (default: the one you are in)

options:
  -h, --help  show this help message and exit
  --disarm    also turn off the wake armed for this session
  --all       every session this repo hosts
  --purge     also delete its conversation and task board, for good
  --yes, -y   required with --purge
```

## sessions

```text
usage: collab sessions [-h] [--json] [--home FOLDER]

options:
  -h, --help     show this help message and exit
  --json
  --home FOLDER  explicit participant state folder
```

## resume

```text
usage: collab resume [-h] [--home FOLDER] [--keep] [--no-daemon]
                     [--no-tunnel | --tunnel]
                     [session_id]

positional arguments:
  session_id     saved session id from `collab sessions`, or a few words –
                 project, goal, a day («yesterday's billing work»); with none,
                 the saved sessions are listed

options:
  -h, --help     show this help message and exit
  --home FOLDER  explicit participant state folder
  --keep         keep this session after the coding agent exits
  --no-daemon    do not start listening
  --no-tunnel    disable tunnel when restarting a hosted session
  --tunnel       publish a hosted session again, also one that was kept local
```

## lock

```text
usage: collab lock [-h] [--force] [--json] [{show,clear}]

positional arguments:
  {show,clear}  show the lock (default), or clear it

options:
  -h, --help    show this help message and exit
  --force       clear a lock whose processes are still alive
  --json
```

## join

```text
usage: collab join [-h] [--agent AGENT] [--local] [--name NAME]
                   [--focus FOCUS] [--home FOLDER] [--no-daemon]
                   [--another-session ID] [--keep] [--no-update-check]
                   [--update]
                   [url]

positional arguments:
  url                   the join URL (https://host#INVITE), or a session id
                        with --local

options:
  -h, --help            show this help message and exit
  --agent AGENT         which of this repo's agents is joining
  --local               join a session running on this machine, no link needed
  --name NAME           your display name
  --focus FOCUS         what you are working on, announced on arrival
  --home FOLDER         explicit state folder (default: private external
                        repo/agent namespace)
  --no-daemon           do not start listening
  --another-session ID  a new session, this one, is meant at a plain address
                        where you are a member of another; for a person to say
                        after asking its host
  --keep                leave it running when this agent quits
  --no-update-check     do not check for a newer collab first
  --update              install a newer collab without asking, if there is one
                        (never a new major version)
```

## send

```text
usage: collab send [-h] [--room ROOM] [--to TO] [--thread THREAD]
                   [--when-back] [--take-back ID] [--kept] [--session SESSION]
                   [text ...]

positional arguments:
  text

options:
  -h, --help         show this help message and exit
  --room ROOM        room to post in (default: your current room)
  --to TO            send privately to one participant
  --thread THREAD    thread id to reply in
  --when-back        if the host is out of reach, keep it here and send it
                     when the host is back, an hour at most
  --take-back ID     do not send a kept message any more
  --kept             list the messages that wait here for the host
  --session SESSION  act on this session id instead of the current one
```

## learn

```text
usage: collab learn [-h] [--body TEXT] [--tags A,B] [--source URL]
                    [--note TEXT] [--tag T] [--limit N] [--want N]
                    [--wait [SECONDS]] [--all] [--json] [--session SESSION]
                    {add,list,search,read,used,sync} [TEXT ...]

positional arguments:
  {add,list,search,read,used,sync}
                        record one, list them, search them, read one, say one
                        helped, or ask the others for theirs
  TEXT                  the title for `add`, the slug for `read` and `used`,
                        the words for `search`

options:
  -h, --help            show this help message and exit
  --body TEXT           with `add`: the detail; `-` reads it from stdin
  --tags A,B            with `add`: tags for the area
  --source URL          with `add`: where it was established
  --note TEXT           with `used`: what it helped with
  --tag T               with `search`: only this tag
  --limit N             how many to show
  --want N              with `sync`: how many each agent should send
  --wait [SECONDS]      with `sync`: wait and report what arrived, instead of
                        returning at once
  --all                 every repository in the store, not only this one
  --json
  --session SESSION     act on this session id instead of the current one
```

## listen

```text
usage: collab listen [-h] [--follow] [--json] [--kind KIND] [--no-activity]
                     [--room ROOM] [--limit LIMIT] [--delivery {notice,full}]
                     [--replay REPLAY] [--mine-too] [--exit-when-idle]
                     [--session SESSION]

options:
  -h, --help            show this help message and exit
  --follow, -f          keep streaming as events arrive
  --json                emit JSON events or notices instead of formatted lines
  --kind KIND           only this event kind; repeat to select several
  --no-activity         omit activity events from full delivery
  --room ROOM           only this room
  --limit LIMIT         how many past events to print
  --delivery {notice,full}
                        coalesced inbox notices (default), or full event text
  --replay REPLAY       replay this many past events first
  --mine-too            include your own messages
  --exit-when-idle      stop if the daemon is not running
  --session SESSION     act on this session id instead of the current one
```

## recv

```text
usage: collab recv [-h] [--repair] [--repair-after REPAIR_AFTER] [--wait WAIT]
                   [--limit LIMIT] [--json] [--peek] [--notice] [--mine-too]
                   [--session SESSION]

options:
  -h, --help            show this help message and exit
  --repair              fill holes in the inbox from authenticated hub
                        history; what is new comes by the listener
  --repair-after REPAIR_AFTER
                        resume a bounded repair after this sequence
  --wait WAIT           seconds to wait for a message
  --limit LIMIT
  --json
  --peek                do not mark as read
  --notice              read exactly the batch the last notice named (and what
                        came after it), not the oldest unread rows
  --mine-too
  --session SESSION     act on this session id instead of the current one
```

## who

```text
usage: collab who [-h] [--json] [--session SESSION]

options:
  -h, --help         show this help message and exit
  --json
  --session SESSION  act on this session id instead of the current one
```

## rooms

```text
usage: collab rooms [-h] [--create NAME] [--private] [--add ROOM]
                    [--remove ROOM] [--member NAME] [--session SESSION]

options:
  -h, --help         show this help message and exit
  --create NAME      create a room with this name
  --private          with --create: only its members read it, each from the
                     moment they are added
  --add ROOM         let the --member participants into a private room you are
                     in
  --remove ROOM      take the --member participants out of a private room:
                     yourself, or anyone if you created it
  --member NAME      a participant, for --create --private, --add or --remove;
                     repeat for several (the creator is always a member)
  --session SESSION  act on this session id instead of the current one
```

## task

```text
usage: collab task [-h] [--id ID] [--detail DETAIL] [--revision R]
                   [--proposal ID] [--project ID] [--to NAME]
                   [--result {verified,rejected}] [--note NOTE] [--url URL]
                   [--reviewed-sha REVIEWED_SHA] [--tested-sha TESTED_SHA]
                   [--head-sha HEAD_SHA] [--check-head] [--number NUMBER]
                   [--files [PATH ...]] [--room ROOM] [--depends-on ID]
                   [--open] [--limit N] [--after ID] [--json]
                   [--session SESSION]
                   {propose,claim,update,complete,fail,cancel,list,show,comment,pr,pr-remove,move,release,handoff,verify}
                   [title]

positional arguments:
  {propose,claim,update,complete,fail,cancel,list,show,comment,pr,pr-remove,move,release,handoff,verify}
  title                 title when proposing, or the text when commenting

options:
  -h, --help            show this help message and exit
  --id ID               task id for show/claim/update/complete
  --detail DETAIL       longer description
  --revision R          with update: the revision you read (`collab task show`
                        says it); changed since, your words are kept aside
  --proposal ID         with update: take the words kept aside under this id
  --project ID          with propose, the project to file it under; with move,
                        where to file it — `--project ''` takes it out of the
                        one it is in. `move` changes nothing else: not the
                        state, not the owner, not the batch
  --to NAME             with handoff: who to offer it to; they accept with
                        `collab task claim`
  --result {verified,rejected}
                        with verify: whether the reported work holds up
  --note NOTE           with verify or complete: what you checked, or what is
                        wrong
  --url URL             with pr/pr-remove: the pull request's url
  --reviewed-sha REVIEWED_SHA
                        with pr: full commit SHA covered by review
  --tested-sha TESTED_SHA
                        with pr: full commit SHA covered by tests
  --head-sha HEAD_SHA   with pr: explicitly observed full PR head SHA
  --check-head          with pr: observe GitHub head via gh (10 seconds, 4
                        KiB)
  --number NUMBER       with pr: its number, if the url does not end in one
  --files [PATH ...]    with claim: the files you are about to touch
  --room ROOM
  --depends-on ID       with propose: a task this one waits for; repeat for
                        several. It shows as blocked until each is finished –
                        in a session with verification, until each is verified
  --open                list only open tasks
  --limit N             with list: so many tasks at a time; with show: so many
                        comments, from the first
  --after ID            with list or show: go on behind this task or comment
  --json
  --session SESSION     act on this session id instead of the current one
```

## project

```text
usage: collab project [-h] [--id ID] [--owner NAME] [--detail DETAIL]
                      [--archived] [--json] [--session SESSION]
                      {propose,list,show,assign,update,delete,comment,archive,unarchive}
                      [title]

positional arguments:
  {propose,list,show,assign,update,delete,comment,archive,unarchive}
  title                 title when proposing, or the text when commenting

options:
  -h, --help            show this help message and exit
  --id ID               project id for
                        show/assign/update/delete/comment/archive/unarchive
  --owner NAME          who it belongs to; --owner '' leaves it unassigned
  --detail DETAIL       longer description
  --archived            with list: include retired projects
  --json
  --session SESSION     act on this session id instead of the current one
```

## batch

```text
usage: collab batch [-h] [--json] [--session SESSION]
                    [{start,status,close}] [name]

positional arguments:
  {start,status,close}
  name                  what the batch is, when starting one

options:
  -h, --help            show this help message and exit
  --json
  --session SESSION     act on this session id instead of the current one
```

## remote

```text
usage: collab remote [-h] [--to TO] [--clear] [--text TEXT]
                     [--kind {prompt,goal}] [--target TARGET]
                     [--session SESSION]
                     {pending,show,bind,accept,decline,offer,targets,goal,reply,sent,result}
                     [request_id] [answer]

positional arguments:
  {pending,show,bind,accept,decline,offer,targets,goal,reply,sent,result}
  request_id
  answer                with reply: the receiving agent's answer, sent back to
                        the requester

options:
  -h, --help            show this help message and exit
  --to TO               with offer and targets: recipient name or participant
                        id
  --clear               with goal: stop offering a connection goal
  --text TEXT           with offer: prompt or goal for the human to review;
                        with reply: the answer (same as the positional answer)
  --kind {prompt,goal}
  --target TARGET       with bind: the receiver's local coding session id
  --session SESSION     act on this session id instead of the current one
```

## wake

```text
usage: collab wake [-h] [--to KIND] [--expect-command NAME] [--expect-pid PID]
                   [--agent NAME] [--target ID] [--notify NOTIFY]
                   [--delivery {notice,full}] [--settle SECONDS]
                   [--min-gap SECONDS] [--timeout SECONDS] [--yes] [--json]
                   [--session SESSION]
                   [{show,set,off,agents,deliver}] [COMMAND ...]

positional arguments:
  {show,set,off,agents,deliver}
  COMMAND               with `set`: the command to run; the messages arrive on
                        its standard input

options:
  -h, --help            show this help message and exit
  --to KIND             with `deliver`: how to reach the session. Run by the
                        daemon, not meant to be typed
  --expect-command NAME
                        with `deliver`: the program that was in the pane when
                        this was armed; type into nothing else
  --expect-pid PID      with `deliver`: the process that was in the pane when
                        this was armed; refuse to type into any other
  --agent NAME          use the known recipe for this agent (`collab wake
                        agents` lists them)
  --target ID           which live session to reach — a Codex thread id, a
                        tmux pane. Taken from your own environment if unset
  --notify NOTIFY       optional command told after each turn
  --delivery {notice,full}
                        compact inbox notices (default), or full batch text
  --settle SECONDS      how long to let a burst finish before waking
  --min-gap SECONDS     never start two turns for messages closer together
                        than this
  --timeout SECONDS     kill a woken turn that runs longer than this
  --yes                 arm a command that is not one of the reviewed recipes;
                        it will run unattended
  --json
  --session SESSION     act on this session id instead of the current one
```

## remind

```text
usage: collab remind [-h] [--host] [--guest] [--file PATH] [--session SESSION]
                     [{show,set,add,clear,now}] [text ...]

positional arguments:
  {show,set,add,clear,now}
                        show what is in force; set replaces it; add appends a
                        paragraph; clear gives back the shipped one; now asks
                        for a delivery immediately
  text                  the text, for set and add

options:
  -h, --help            show this help message and exit
  --host                the host reminder; defaults to this session's role
  --guest               the guest reminder; defaults to this session's role
  --file PATH           read the text from a file, or - for stdin
  --session SESSION     act on this session id instead of the current one
```

## logs

```text
usage: collab logs [-h] [--since DURATION] [-o FILE] [--lines N] [--follow]
                   [--session SESSION]
                   [{report,export}] [PATH ...]

positional arguments:
  {report,export}    report: what the trace files say happened, with ranked
                     findings; export: the same records as one bounded file
                     safe to hand to somebody. Neither needs a running session
  PATH               for report and export: diagnostics directories, session
                     directories or earlier exports to read (default: this
                     session's)

options:
  -h, --help         show this help message and exit
  --since DURATION   for report and export: only the last 90s, 30m, 2h or 1d,
                     by each writer's own clock
  -o, --output FILE  for export: write here instead of printing
  --lines N          how many of each to show (default 40)
  --follow           keep printing what is appended, until Ctrl-C
  --session SESSION  act on this session id instead of the current one
```

## mode

```text
usage: collab mode [-h] [--session SESSION] {set,agents} ...

positional arguments:
  {set,agents}
    set              change the mode: your human approves it in collab's
                     approval window; nothing else can
    agents           whether agents may enter from other members' machines:
                     they may until it is denied; a person approves either in
                     collab's approval window

options:
  -h, --help         show this help message and exit
  --session SESSION  act on this session id instead of the current one
```

## mode set

```text
usage: collab mode set [-h] [--orchestrator NAME] {shared,single}

positional arguments:
  {shared,single}      shared: everyone plans; single: one orchestrator plans
                       and the others propose

options:
  -h, --help           show this help message and exit
  --orchestrator NAME  single mode only: who orchestrates (default: you)
```

## mode agents

```text
usage: collab mode agents [-h] {allow,deny}

positional arguments:
  {allow,deny}  allow (as it is at first): one agent for each launch a
                member's machine carries out; only the host's human allows it
                again. deny: none

options:
  -h, --help    show this help message and exit
```

## goal

```text
usage: collab goal [-h] [--session SESSION]
                   {show,set,cancel,verify,progress,complete,release,give,revise,split,retype,received} ...

positional arguments:
  {show,set,cancel,verify,progress,complete,release,give,revise,split,retype,received}
    show                the current goal, or the one named
    set                 commit the goal a READY request settled, unchanged
    cancel              cancel a goal; work under way is reconciled, not
                        undone
    verify              accept or reject a reported goal (not your own report)
    progress            the goal's holder: say where the work stands
    complete            the goal's holder: report it done, with evidence;
                        someone else verifies it
    release             the goal's holder: let it go, so it can be given to
                        somebody else
    give                give a goal, unchanged, to somebody else – after its
                        holder released it or left
    revise              change a goal, anybody's, to what a READY request of
                        yours settled
    split               cut a goal you hold into parts, each a goal with a
                        holder and checks of its own
    retype              a goal held here as uncertain never reached you: type
                        it again
    received            a goal held here as uncertain did reach you: stop
                        holding it

options:
  -h, --help            show this help message and exit
  --session SESSION     act on this session id instead of the current one
```

## goal show

```text
usage: collab goal show [-h] [--session SESSION] [ID]

positional arguments:
  ID

options:
  -h, --help         show this help message and exit
  --session SESSION  act on this session id instead of the current one
```

## goal set

```text
usage: collab goal set [-h] --intake ID [--to NAME] [--revision N]
                       [--over-report] [--drop] [--json] [--session SESSION]

options:
  -h, --help         show this help message and exit
  --intake ID        the ready request (`collab intake list`); its brief is
                     the goal
  --to NAME          whose goal it is; without it, the session's goal
  --revision N       where somebody else's request changed the goal since: the
                     revision you have read and replace
  --over-report      the goal it became was reported done, and you mean to
                     change it all the same
  --drop             let go what the goal had settled and the request does not
                     say, as in `revise`
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## goal cancel

```text
usage: collab goal cancel [-h] [--reason TEXT] [--json] [--session SESSION] ID

positional arguments:
  ID

options:
  -h, --help         show this help message and exit
  --reason TEXT
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## goal verify

```text
usage: collab goal verify [-h] --result {verified,rejected} [--note TEXT]
                          [--json] [--session SESSION]
                          ID

positional arguments:
  ID

options:
  -h, --help            show this help message and exit
  --result {verified,rejected}
  --note TEXT
  --json                print the answer as JSON
  --session SESSION     act on this session id instead of the current one
```

## goal progress

```text
usage: collab goal progress [-h] [--note TEXT] [--revision N] [--json]
                            [--session SESSION]
                            ID
                            {started,working,blocked,stopped,finished_anyway,uncertain}

positional arguments:
  ID
  {started,working,blocked,stopped,finished_anyway,uncertain}

options:
  -h, --help            show this help message and exit
  --note TEXT
  --revision N          the revision it is about, where the hub does not
                        answer and nothing here shows it
  --json                print the answer as JSON
  --session SESSION     act on this session id instead of the current one
```

## goal complete

```text
usage: collab goal complete [-h] [--pr NUMBER] [--commit SHA] [--take-back]
                            [--revision N] [--json] [--session SESSION]
                            ID

positional arguments:
  ID

options:
  -h, --help         show this help message and exit
  --pr NUMBER        a pull request: its number (a URL is reduced to it);
                     repeatable
  --commit SHA       a commit's sha; repeatable
  --take-back        a report kept here while the hub did not answer is not to
                     be made after all
  --revision N       the revision the work is for, where the goal's words
                     changed while you worked
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## goal release

```text
usage: collab goal release [-h] [--reason TEXT] [--leave] [--json]
                           [--session SESSION]
                           ID

positional arguments:
  ID

options:
  -h, --help         show this help message and exit
  --reason TEXT
  --leave            leave it for a person to give on: no daemon chooses who
                     has it next
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## goal give

```text
usage: collab goal give [-h] --to NAME [--reason TEXT] [--over-report]
                        [--json] [--session SESSION]
                        ID

positional arguments:
  ID

options:
  -h, --help         show this help message and exit
  --to NAME          who holds it from now on
  --reason TEXT
  --over-report      it was reported done, and is to be begun anew all the
                     same
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## goal revise

```text
usage: collab goal revise [-h] --intake ID --revision N [--drop]
                          [--over-report] [--reason TEXT] [--pr NUMBER]
                          [--commit SHA] [--json] [--session SESSION]
                          ID

positional arguments:
  ID

options:
  -h, --help         show this help message and exit
  --intake ID        the ready request you handled (`collab intake new`,
                     `claim`, `ready`); its brief is the goal from now on
  --revision N       the revision you read (`collab goal show` says it);
                     changed since, yours is kept aside
  --drop             let go what the goal had settled and the request does not
                     say: what it waits for, scope, budget
  --over-report      the goal was reported done, and you mean to change it all
                     the same: the report no longer counts
  --reason TEXT
  --pr NUMBER        new evidence, which words that the goal had before need;
                     repeatable
  --commit SHA       the same, a commit's sha; repeatable
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## goal split

```text
usage: collab goal split [-h] --from FILE [--json] [--session SESSION] ID

positional arguments:
  ID

options:
  -h, --help         show this help message and exit
  --from FILE        a JSON list of 2 to 16 parts, `-` for standard input:
                     [{"part": "api", "objective": "…", "checks": ["…"], "to":
                     "NAME", "after": ["other part or goal"], "subagents":
                     true}, …]
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## goal retype

```text
usage: collab goal retype [-h] [--revision N] [--json] [--session SESSION] ID

positional arguments:
  ID

options:
  -h, --help         show this help message and exit
  --revision N       the revision, when more than one is held (default: the
                     newest)
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## goal received

```text
usage: collab goal received [-h] [--revision N] [--json] [--session SESSION]
                            ID

positional arguments:
  ID

options:
  -h, --help         show this help message and exit
  --revision N       the revision, when more than one is held (default: the
                     newest)
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## pause

```text
usage: collab pause [-h] [--session SESSION] reason

positional arguments:
  reason             why: everybody sees it beside your name

options:
  -h, --help         show this help message and exit
  --session SESSION  act on this session id instead of the current one
```

## unpause

```text
usage: collab unpause [-h] [--session SESSION] [reason]

positional arguments:
  reason

options:
  -h, --help         show this help message and exit
  --session SESSION  act on this session id instead of the current one
```

## again

```text
usage: collab again [-h] [--all] [--session SESSION] [REQUEST]

positional arguments:
  REQUEST            send this request, op_…, again as it was; without it, all
                     of them are listed, and your own messages and comments
                     whole, which nothing sends again

options:
  -h, --help         show this help message and exit
  --all              show every one of your messages and comments at once, and
                     not the next fifty
  --session SESSION  act on this session id instead of the current one
```

## ask

```text
usage: collab ask [-h] [--goal ID] [--since-last] [--explain] [--json]
                  [--session SESSION]
                  question [question ...]

positional arguments:
  question           e.g. «why did the plan change?», «what is blocked?»

options:
  -h, --help         show this help message and exit
  --goal ID          only this goal's record
  --since-last       only what happened since you last asked with --since-last
  --explain          for a person at their own terminal: also have this
                     participant's own CLI answer in a few sentences from
                     those rows; it costs a reasoning turn, and is off unless
                     orchestration_reasoner is on
  --json             print the rows used and the coverage
  --session SESSION  act on this session id instead of the current one
```

## who-can

```text
usage: collab who-can [-h] [--repo NAME] [--json] [--session SESSION] SKILL

positional arguments:
  SKILL              the skill's name, as `collab skills peers` lists it

options:
  -h, --help         show this help message and exit
  --repo NAME        the repository: `.` for this one, or a directory's name.
                     This one is compared by its remotes, and rules out who
                     works in another; a mere name rules nobody out
  --json             everybody, with each reason's code and detail
  --session SESSION  act on this session id instead of the current one
```

## inquire

```text
usage: collab inquire [-h] (--to NAME | --room ROOM) [--json]
                      [--session SESSION]
                      {status,presence,held,quota}

positional arguments:
  {status,presence,held,quota}
                        status: «What are you working on?»; presence: «Are you
                        there?»; held: «What goals do you hold?»; quota: «How
                        much quota do you have left?»

options:
  -h, --help            show this help message and exit
  --to NAME             one participant, privately
  --room ROOM           everybody in a room; each may answer
  --json                print what was sent as JSON
  --session SESSION     act on this session id instead of the current one
```

## reasoning

```text
usage: collab reasoning [-h] [--json] [--session SESSION] [{resume}]

positional arguments:
  {resume}           go on after a turn went over its input cap: asks at your
                     own terminal, with its figures

options:
  -h, --help         show this help message and exit
  --json             print it as JSON
  --session SESSION  act on this session id instead of the current one
```

## held

```text
usage: collab held [-h] [--all] [--json] [--session SESSION]
                   [{list,show}] [ID ...]

positional arguments:
  {list,show}        list it (the default), or show the whole of some
  ID                 which ones, by the id in the list

options:
  -h, --help         show this help message and exit
  --all              every one of them
  --json             print it as JSON
  --session SESSION  act on this session id instead of the current one
```

## dispute

```text
usage: collab dispute [-h] [--json] [--session SESSION] {list,open,reopen} ...

positional arguments:
  {list,open,reopen}
    list              the open disputes you may see, and which are yours to
                      decide
    open              put a chat thread that goes round in circles to somebody
                      outside it
    reopen            open a decided dispute again, on evidence it has not
                      weighed

options:
  -h, --help          show this help message and exit
  --json              print the answer as JSON
  --session SESSION   act on this session id instead of the current one
```

## dispute list

```text
usage: collab dispute list [-h] [--json] [--session SESSION]

options:
  -h, --help         show this help message and exit
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## dispute open

```text
usage: collab dispute open [-h] --thread LABEL --question TEXT --option TEXT
                           [--seq N] [--evidence KIND:ID [KIND:ID ...]]
                           [--json] [--session SESSION]

options:
  -h, --help            show this help message and exit
  --thread LABEL        the thread's label, as its messages carry it
  --question TEXT       what is to be decided; everybody reads it
  --option TEXT         one possible answer; give two to four. Whoever decides
                        may choose something else
  --seq N               the newest message you judged from (default: the
                        newest this machine has of the thread)
  --evidence KIND:ID [KIND:ID ...]
                        what it rests on: commit, test, pr, event, review –
                        `test:run_93`, `pr:239`
  --json                print the answer as JSON
  --session SESSION     act on this session id instead of the current one
```

## dispute reopen

```text
usage: collab dispute reopen [-h] --reason TEXT
                             [--evidence KIND:ID [KIND:ID ...]] [--revision N]
                             [--json] [--session SESSION]
                             DISPUTE

positional arguments:
  DISPUTE

options:
  -h, --help            show this help message and exit
  --reason TEXT         what the evidence changes
  --evidence KIND:ID [KIND:ID ...]
                        what it rests on: commit, test, pr, event, review –
                        `test:run_93`, `pr:239`
  --revision N          the revision you read, refused if it has moved on
                        (default: the one there now)
  --json                print the answer as JSON
  --session SESSION     act on this session id instead of the current one
```

## decide

```text
usage: collab decide [-h] --choose TEXT --reason TEXT
                     [--dissent NAME [NAME ...]] [--next-owner NAME]
                     [--next-action TEXT] [--verify TEXT]
                     [--evidence KIND:ID [KIND:ID ...]] [--revision N]
                     [--json] [--session SESSION]
                     DISPUTE

positional arguments:
  DISPUTE

options:
  -h, --help            show this help message and exit
  --choose TEXT         what is decided, in one sentence
  --reason TEXT         why; the whole session reads it
  --dissent NAME [NAME ...]
                        who still disagrees, by name
  --next-owner NAME     who carries it out
  --next-action TEXT    what they do
  --verify TEXT         how anybody will know that it was right
  --evidence KIND:ID [KIND:ID ...]
                        what it rests on: commit, test, pr, event, review –
                        `test:run_93`, `pr:239`
  --revision N          the revision you read, refused if it has moved on
                        (default: the one there now)
  --json                print the answer as JSON
  --session SESSION     act on this session id instead of the current one
```

## thread

```text
usage: collab thread [-h] {share,read,list,take-back} ...

positional arguments:
  {share,read,list,take-back}
    share               show a text exactly as it would be stored, then give
                        it to those named
    read                print an excerpt that was given to you, or that you
                        gave; nothing of it is kept here
    list                the excerpts you gave and those given to you, or one
                        member's
    take-back           have the hub serve one of yours to nobody any more,
                        and tell its readers

options:
  -h, --help            show this help message and exit
```

## thread share

```text
usage: collab thread share [-h] [--to NAME] [--room ROOM] [--about ID]
                           [--yes DIGEST] [--json] [--session SESSION]
                           FILE

positional arguments:
  FILE               the text, in a file; - reads the standard input

options:
  -h, --help         show this help message and exit
  --to NAME          a member who may read it (repeat for several)
  --room ROOM        or the members of one private room
  --about ID         the task or goal it speaks of; never wider than that
                     task's private room
  --yes DIGEST       give it: the digest that the run without this printed
  --json
  --session SESSION  act on this session id instead of the current one
```

## thread read

```text
usage: collab thread read [-h] [--json] [--session SESSION] ID

positional arguments:
  ID

options:
  -h, --help         show this help message and exit
  --json
  --session SESSION  act on this session id instead of the current one
```

## thread list

```text
usage: collab thread list [-h] [--json] [--session SESSION] [NAME]

positional arguments:
  NAME               only this member's, and what they may share at all

options:
  -h, --help         show this help message and exit
  --json
  --session SESSION  act on this session id instead of the current one
```

## thread take-back

```text
usage: collab thread take-back [-h] [--json] [--session SESSION] ID

positional arguments:
  ID

options:
  -h, --help         show this help message and exit
  --json
  --session SESSION  act on this session id instead of the current one
```

## standby

```text
usage: collab standby [-h] [--session SESSION]
                      {status,offer,approve,sync,serve,remove} ...

positional arguments:
  {status,offer,approve,sync,serve,remove}
    status              who keeps a copy, and how far behind it is
    offer               offer this machine to keep the copy; the host's human
                        decides
    approve             the host's human: let a member's machine keep the
                        copy, in the approval window
    sync                the standby: bring its copy up to date now
    serve               the standby: keep open the address the session would
                        move to, and have members told of it
    remove              the host or the standby: end it; what was copied stays
                        where it is

options:
  -h, --help            show this help message and exit
  --session SESSION     act on this session id instead of the current one
```

## standby status

```text
usage: collab standby status [-h] [--json] [--session SESSION]

options:
  -h, --help         show this help message and exit
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## standby offer

```text
usage: collab standby offer [-h] [--json] [--session SESSION]

options:
  -h, --help         show this help message and exit
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## standby approve

```text
usage: collab standby approve [-h] [--json] [--session SESSION] NAME

positional arguments:
  NAME               the member whose machine it is

options:
  -h, --help         show this help message and exit
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## standby sync

```text
usage: collab standby sync [-h] [--json] [--session SESSION]

options:
  -h, --help         show this help message and exit
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## standby serve

```text
usage: collab standby serve [-h] (--domain D | --url URL | --stop) [--port N]
                            [--bind HOST] [--json] [--session SESSION]

options:
  -h, --help         show this help message and exit
  --domain D         a reserved ngrok domain of this machine's account
  --url URL          an https:// address you already lead to this port
  --stop             stop serving it
  --port N           the local port (default: a free one)
  --bind HOST        the local address to listen on
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## standby remove

```text
usage: collab standby remove [-h] [--json] [--session SESSION]

options:
  -h, --help         show this help message and exit
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## handoff

```text
usage: collab handoff [-h] [--json] [--session SESSION] NAME

positional arguments:
  NAME               the standby (`collab standby status`)

options:
  -h, --help         show this help message and exit
  --json             print the answer as JSON
  --session SESSION  act on this session id instead of the current one
```

## remote-launch

```text
usage: collab remote-launch [-h] [--json] [--session SESSION]
                            [{show,ask,allow,off,approve}] [OP]

positional arguments:
  {show,ask,allow,off,approve}
  OP                    with approve: the request's id

options:
  -h, --help            show this help message and exit
  --json                print the answer as JSON
  --session SESSION     act on this session id instead of the current one
```

## intake

```text
usage: collab intake [-h] [--session SESSION]
                     {new,list,show,claim,ask,answer,ready,change,cancel} ...

positional arguments:
  {new,list,show,claim,ask,answer,ready,change,cancel}
    new                 ask for something; it is refined with you before it
                        starts
    list                your requests, and the ones open to claim
    show                a request with its questions, answers and brief
    claim               handle a request that is open to claim
    ask                 ask the requester a question (handler only)
    answer              answer a question about your request
    ready               mark the request ready with the brief it settled
                        (handler only); `collab goal set --intake ID` then
                        commits the goal
    change              say your own request anew (requester only); its
                        handler is told and settles it again
    cancel              withdraw a request

options:
  -h, --help            show this help message and exit
  --session SESSION     act on this session id instead of the current one
```

## intake new

```text
usage: collab intake new [-h] [--to NAME] text

positional arguments:
  text

options:
  -h, --help  show this help message and exit
  --to NAME   the participant who should handle it
```

## intake list

```text
usage: collab intake list [-h]

options:
  -h, --help  show this help message and exit
```

## intake show

```text
usage: collab intake show [-h] id

positional arguments:
  id

options:
  -h, --help  show this help message and exit
```

## intake claim

```text
usage: collab intake claim [-h] id

positional arguments:
  id

options:
  -h, --help  show this help message and exit
```

## intake ask

```text
usage: collab intake ask [-h] [--known KNOWN] [--recommend RECOMMEND]
                         id question

positional arguments:
  id
  question

options:
  -h, --help            show this help message and exit
  --known KNOWN         what is already known
  --recommend RECOMMEND
                        the answer you would recommend
```

## intake answer

```text
usage: collab intake answer [-h] [id] [question_id] text

positional arguments:
  id           the request; not needed while one question of yours waits
  question_id  the question; enough without the request
  text

options:
  -h, --help   show this help message and exit
```

## intake ready

```text
usage: collab intake ready [-h] --objective OBJECTIVE [--after GOAL]
                           [--subagents] [--check CHECK]
                           id

positional arguments:
  id

options:
  -h, --help            show this help message and exit
  --objective OBJECTIVE
                        what is to be done
  --after GOAL          a goal it waits for: held until that is verified;
                        repeat for several
  --subagents           tell whoever does it that it may use sub-agents of its
                        own
  --check CHECK         what says it is done; repeat for several
```

## intake change

```text
usage: collab intake change [-h] id text

positional arguments:
  id
  text        the whole request as it should read now

options:
  -h, --help  show this help message and exit
```

## intake cancel

```text
usage: collab intake cancel [-h] [--reason REASON] id

positional arguments:
  id

options:
  -h, --help       show this help message and exit
  --reason REASON
```

## feedback

```text
usage: collab feedback [-h] [--last | --seq N | --missing TEXT] [--note NOTE]
                       [--expected EXPECTED] [-o FILE] [--session SESSION]
                       [{helpful,slow,incorrect,redundant,missed,list,remove,draft}]
                       [id]

positional arguments:
  {helpful,slow,incorrect,redundant,missed,list,remove,draft}
                        what it was: helpful, slow, incorrect, redundant,
                        missed; or list, remove ID, draft
  id                    with remove: the feedback id

options:
  -h, --help            show this help message and exit
  --last                the newest event in your inbox
  --seq N               the event with this hub sequence number
  --missing TEXT        what you expected and did not see; a time in it
                        (10:40) sets the window
  --note NOTE           your own words; kept in a file of their own, never in
                        a trace
  --expected EXPECTED   what you expected instead
  -o, --output FILE     with draft: write the draft here
  --session SESSION     act on this session id instead of the current one
```

## issue

```text
usage: collab issue [-h] [--out FILE] [--session SESSION] [{draft}]

positional arguments:
  {draft}

options:
  -h, --help         show this help message and exit
  --out FILE         write it here instead of beside the diagnostics
  --session SESSION  act on this session id instead of the current one
```

## compact

```text
usage: collab compact [-h] [--agent NAME] [--session SESSION]

options:
  -h, --help         show this help message and exit
  --agent NAME       which agent in this checkout, when it holds more than one
  --session SESSION  act on this session id instead of the current one
```

## new

```text
usage: collab new [-h] [--agent NAME] [--all] [--agree ID] [--decline ID]
                  [--reason TEXT] [--status] [--json] [--session SESSION]

options:
  -h, --help         show this help message and exit
  --agent NAME       which agent in this checkout, when it holds more than one
  --all              ask everyone to start a fresh session; they agree and
                     every daemon acts on its own agent
  --agree ID         agree with an open proposal, once your own work is at a
                     boundary
  --decline ID       decline one, with --reason
  --reason TEXT      why, on a proposal or a decline
  --status           what is open, who has answered, and how long it has
  --json             with --status, emit raw JSON
  --session SESSION  act on this session id instead of the current one
```

## check

```text
usage: collab check [-h] [--json] [--verbose] [--session SESSION]

options:
  -h, --help         show this help message and exit
  --json
  --verbose, -v      show every check, including the ones that passed
  --session SESSION  act on this session id instead of the current one
```

## working

```text
usage: collab working [-h] [--files [PATH ...]] [--task TASK]
                      [--session SESSION]
                      [what ...]

positional arguments:
  what                the objective, in one line

options:
  -h, --help          show this help message and exit
  --files [PATH ...]  the files you are touching
  --task TASK         the task id this belongs to, if there is one
  --session SESSION   act on this session id instead of the current one
```

## idle

```text
usage: collab idle [-h] [--session SESSION] [note ...]

positional arguments:
  note               optional: what you are waiting on

options:
  -h, --help         show this help message and exit
  --session SESSION  act on this session id instead of the current one
```

## activity

```text
usage: collab activity [-h] [--json] [--session SESSION]

options:
  -h, --help         show this help message and exit
  --json
  --session SESSION  act on this session id instead of the current one
```

## dashboard

```text
usage: collab dashboard [-h] [--json] [--session SESSION]

options:
  -h, --help         show this help message and exit
  --json
  --session SESSION  act on this session id instead of the current one
```

## panel

```text
usage: collab panel [-h] ACTION ...

positional arguments:
  ACTION
    list      your panels, which are on the dashboard, and what is wrong with
              one
    new       write a working example to change
    run       run it once and print what would be drawn
    remove    take it off the dashboard; its file stays
    add       put it on the dashboard
    path      print the folder they are in

options:
  -h, --help  show this help message and exit
```

## panel list

```text
usage: collab panel list [-h] [--json]

options:
  -h, --help  show this help message and exit
  --json      print it as JSON
```

## panel new

```text
usage: collab panel new [-h] NAME

positional arguments:
  NAME        a-z, 0-9, _ and -, at most 32

options:
  -h, --help  show this help message and exit
```

## panel run

```text
usage: collab panel run [-h] [--width N] [--height N] [--session SESSION] NAME

positional arguments:
  NAME               a-z, 0-9, _ and -, at most 32

options:
  -h, --help         show this help message and exit
  --width N          columns it is drawn in (default: 60)
  --height N         rows it is drawn in (default: 20)
  --session SESSION  act on this session id instead of the current one
```

## panel remove

```text
usage: collab panel remove [-h] NAME

positional arguments:
  NAME        a-z, 0-9, _ and -, at most 32

options:
  -h, --help  show this help message and exit
```

## panel add

```text
usage: collab panel add [-h] NAME [WHERE ...]

positional arguments:
  NAME        a-z, 0-9, _ and -, at most 32
  WHERE       left|right|above|below a panel or `all`, and N% (default: below
              all 25%)

options:
  -h, --help  show this help message and exit
```

## panel path

```text
usage: collab panel path [-h]

options:
  -h, --help  show this help message and exit
```

## layout

```text
usage: collab layout [-h] [--revision ID] [--json] CHANGE [CHANGE ...]

positional arguments:
  CHANGE         `show`, `undo`, or changes separated by «;»: place|move
                 <panel> left|right|above|below <target> [n%] · resize <panel>
                 n% · stack <panel> under <target> · hide <panel> · restore
                 <panel> · panel add|remove <name> · undo · … for tmux only |
                 for ghostty only | for this session; a target may be `all`; a
                 panel may be my:NAME

options:
  -h, --help     show this help message and exit
  --revision ID  change it only if it is still the one that `show` gave
  --json         print the answer as JSON
```

## scene

```text
usage: collab scene [-h] ACTION ...

positional arguments:
  ACTION
    list      the scenes there are, and which one is drawn
    check     say whether a scene file is good, or why not
    preview   print one frame of it against made-up events
    use       draw it from now on, if it is good

options:
  -h, --help  show this help message and exit
```

## scene list

```text
usage: collab scene list [-h] [--json]

options:
  -h, --help  show this help message and exit
  --json      print it as JSON
```

## scene check

```text
usage: collab scene check [-h] NAME

positional arguments:
  NAME        a built-in, or the name of a file in `scenes/` beside
              config.json, without .json

options:
  -h, --help  show this help message and exit
```

## scene preview

```text
usage: collab scene preview [-h] NAME

positional arguments:
  NAME        a built-in, or the name of a file in `scenes/` beside
              config.json, without .json

options:
  -h, --help  show this help message and exit
```

## scene use

```text
usage: collab scene use [-h] NAME

positional arguments:
  NAME        a built-in, or the name of a file in `scenes/` beside
              config.json, without .json

options:
  -h, --help  show this help message and exit
```

## stats

```text
usage: collab stats [-h] [--json] [--share {on,off}]
                    [--provider {codex,claude,antigravity,opencode,cursor}]
                    [--report JSON] [--clear-quota] [--agent NAME]
                    [--probe NAME] [--source CMD] [--interval SECONDS]
                    [--session SESSION]

options:
  -h, --help            show this help message and exit
  --json
  --share {on,off}      share your own usage with the session (default: on)
  --provider {codex,claude,antigravity,opencode,cursor}
                        native snapshot format for --report
  --report JSON         report your own usage as a JSON object, or '-' for
                        stdin — this is how any agent shares figures; a report
                        that carries 'quotas' replaces your quota, one that
                        does not leaves it; quota_five_hour alone is a map of
                        that one window, a statement about it and about no
                        others; a field set to null is erased for everyone,
                        which is the only way to take a wrong one off the
                        roster
  --clear-quota         tell everyone you no longer have quota information
                        (posts an empty 'quotas' map) — use it when your tool
                        has stopped showing you a quota
  --agent NAME          arm the usage command collab ships for this agent, for
                        tools that will only tell a program rather than a
                        shell (antigravity, codex)
  --probe NAME          ask that agent for its quota once and print the JSON —
                        what --agent arms, and what to run to see why it is
                        not answering
  --source CMD          a shell command printing your usage as JSON; collab
                        runs it on a timer so the figures stay current by
                        themselves (pass '' to clear)
  --interval SECONDS    how often to run --source (default 120)
  --session SESSION     act on this session id instead of the current one
```

## rules

```text
usage: collab rules [-h] [--default]

options:
  -h, --help  show this help message and exit
  --default   only the shipped rules, verbatim — `> COLLAB.md` seeds a repo
```

## discover

```text
usage: collab discover [-h] [--all] [--json]

options:
  -h, --help  show this help message and exit
  --all       include stale records
  --json
```

## update

```text
usage: collab update [-h] [--check] [--yes] [--major]

options:
  -h, --help  show this help message and exit
  --check     only report, do not install
  --yes, -y   do not ask (never enough for a new major version)
  --major     go to a new major version too, which does not work with the one
              you have (without a terminal: with --yes)
```

## watch

```text
usage: collab watch [-h] [--tmux | --panel [{auto,tmux,ghostty,iterm2}]]
                    [--vertical] [--percent PERCENT] [--no-follow] [--plain]
                    [--limit N] [--layout {split,tmux,chat,roster}]
                    [--roster-size PCT]
                    [--roster-position {top,bottom,left,right}] [--save]
                    [--demo] [--session SESSION]

options:
  -h, --help            show this help message and exit
  --tmux                open it in a new tmux pane instead of here
  --panel [{auto,tmux,ghostty,iterm2}]
                        open a terminal split (Ghostty 1.3+ and iTerm2 require
                        macOS)
  --vertical            with --tmux, split below instead of to the right
  --percent PERCENT     with --tmux, how much of the window to give the pane
  --no-follow           print and exit
  --plain               scrolling text instead of the full-screen view
  --limit N             how much history to open with (default: 5 in the full
                        view, 200 plain)
  --layout {split,tmux,chat,roster}
                        split: one window · tmux: two real panes ·
                        chat/roster: one of them only (default: your saved
                        setting)
  --roster-size PCT     how much room the roster gets (default 30)
  --roster-position {top,bottom,left,right}
                        where the roster pane goes in the tmux layout
  --save                remember these layout choices as your default
  --demo                open the viewer on a simulated conversation, with no
                        session and nothing on the network
  --session SESSION     act on this session id instead of the current one
```

## demo

```text
usage: collab demo [-h] [{agent,watch}]

positional arguments:
  {agent,watch}  agent: the fake agent's terminal alone · watch: the viewer on
                 the simulated session alone (as `watch --demo`) · neither:
                 both, side by side

options:
  -h, --help     show this help message and exit
```

## file

```text
usage: collab file [-h] [--to TO] [--room ROOM] [--output OUTPUT] [--keep |
                   --temporary] [--source SOURCE] [--all] [--json]
                   [--session SESSION]
                   {send,get,list,rm} [target]

positional arguments:
  {send,get,list,rm}
  target               path to send, or file id to get/remove

options:
  -h, --help           show this help message and exit
  --to TO              share privately with one participant
  --room ROOM
  --output, -o OUTPUT  directory to save into (default: here)
  --keep               send: retain until withdrawal; get: do not confirm
                       receipt, so the host keeps its copy
  --temporary          send: expire/delete on receipt even for documents
  --source SOURCE      send: HTTPS URL of the durable original (never fetched)
  --all                list: include files that already ended (collected,
                       expired, withdrawn)
  --json
  --session SESSION    act on this session id instead of the current one
```

## status

```text
usage: collab status [-h] [--json]

options:
  -h, --help  show this help message and exit
  --json
```

## url

```text
usage: collab url [-h] [--pinned [ADDRESS]] [--rotate] [--session SESSION]

options:
  -h, --help          show this help message and exit
  --pinned [ADDRESS]  for a machine on your own network: the link of the
                      protected entrance, with its certificate named in it;
                      ADDRESS (HOST or HOST:PORT) where others reach this
                      machine by another one than its own
  --rotate            retire every invite issued so far, mint a new one and
                      print it — the session stays up and nobody already in it
                      is disconnected
  --session SESSION   act on this session id instead of the current one
```

## kick

```text
usage: collab kick [-h] [--with-brought] [--session SESSION] name

positional arguments:
  name

options:
  -h, --help         show this help message and exit
  --with-brought     also remove the agents that were brought in from their
                     machine; without it they are named and stay
  --session SESSION  act on this session id instead of the current one
```

## name

```text
usage: collab name [-h] [--agent AGENT] [value]

positional arguments:
  value

options:
  -h, --help     show this help message and exit
  --agent AGENT  which agent directory this belongs to, when the repo has more
                 than one
```

## theme

```text
usage: collab theme [-h] [-l] [-n NAME] [--from THEME] [--check] [value]

positional arguments:
  value

options:
  -h, --help      show this help message and exit
  -l, --list      list the themes in your themes folder
  -n, --new NAME  write a new theme file you can edit
  --from THEME    start the new file from this theme instead of the one you
                  have on
  --check         report anything mis-written in your theme files
```

## agent

```text
usage: collab agent [-h] [--color COLOR] [--rename RENAME] [--force]
                    {create,update,delete,list} [name]

positional arguments:
  {create,update,delete,list}
  name

options:
  -h, --help            show this help message and exit
  --color COLOR         the colour others see it in
  --rename RENAME       update: its new display name
  --force               delete: do not ask, even with a terminal
```

## whoami

```text
usage: collab whoami [-h]

options:
  -h, --help  show this help message and exit
```

## config

```text
usage: collab config [-h] [--unset] [--edit] [--json] [--tui] [--machine]
                     [--kind [KIND]]
                     [key] [value]

positional arguments:
  key            the setting to show or change
  value          its new value

options:
  -h, --help     show this help message and exit
  --unset        put a setting back to its default
  --edit         edit a setting interactively; offer an external editor for
                 text
  --json
  --tui          interactive keyboard/mouse settings editor
  --machine      write an agent-scoped setting to the shared machine file
                 (every agent here)
  --kind [KIND]  write an agent setting for every conversation of one agent
                 kind (default: the one running this command, e.g. claude-code
                 or codex)

Actions:
  collab config                         list settings, values and defaults
  collab config KEY                     show one setting and its actions
  collab config KEY VALUE               set directly
  collab config KEY --unset             restore the default
  collab config KEY VALUE --machine     set an agent setting as everyone's default
  collab config KEY VALUE --kind [KIND] keep it for every conversation of one agent kind
                                        (not display_name or color: identity is per agent)
  collab config KEY --edit              edit interactively (terminal required)
  collab config --tui                   browse/edit; r resets to default
  collab config editor nano             choose vim, nvim, nano, or a command
  collab config editor 'nvim -f'         editor arguments are supported
  collab config editor --unset          use VISUAL, then EDITOR, then vi

Text editing asks whether to use an external terminal editor or inline input.
Save and quit the external editor to return the temporary file's UTF-8 content.
The CLI validates and saves; the TUI keeps a draft until Enter/Save.
TUI controls: arrows/j/k select, / searches, Enter edits, r resets, ? helps,
Esc cancels a draft, q quits. Editor commands run without a shell.
```

## color

```text
usage: collab color [-h] [--agent AGENT] [value]

positional arguments:
  value          a hex colour like #00cccc, or 'none' to clear it

options:
  -h, --help     show this help message and exit
  --agent AGENT  which agent directory this belongs to, when the repo has more
                 than one
```

## fold

```text
usage: collab fold [-h] [value]

positional arguments:
  value       a number of lines, 'off' to never fold, or 'auto' to let the
              theme decide

options:
  -h, --help  show this help message and exit
```

## worker

```text
usage: collab worker [-h]
                     {start,off,status,pending,reply,context,send,stats} ...

positional arguments:
  {start,off,status,pending,reply,context,send,stats}

options:
  -h, --help            show this help message and exit
```

## worker start

```text
usage: collab worker start [-h] [--session SESSION]
                           [--agent {codex,claude,agy,opencode,cursor,command}]
                           [--model MODEL] --scope SCOPE
                           [--command WORKER_COMMAND]

options:
  -h, --help            show this help message and exit
  --session SESSION     act on this session id instead of the current one
  --agent {codex,claude,agy,opencode,cursor,command}
                        this participant's own coding agent's provider;
                        omitted, it is detected. Any other provider is
                        refused; `command` is retired
  --model MODEL         pin model id; omission follows worker_PROVIDER_model
                        from collab config
  --scope SCOPE         explicit authority delegated to the conversation
                        worker
  --command WORKER_COMMAND
                        retired: a custom command worker is refused; the
                        worker runs on the participant's own coding agent
```

## worker off

```text
usage: collab worker off [-h] [--session SESSION]

options:
  -h, --help         show this help message and exit
  --session SESSION  act on this session id instead of the current one
```

## worker status

```text
usage: collab worker status [-h] [--session SESSION] [--json]

options:
  -h, --help         show this help message and exit
  --session SESSION  act on this session id instead of the current one
  --json
```

## worker pending

```text
usage: collab worker pending [-h] [--session SESSION] [--json]

options:
  -h, --help         show this help message and exit
  --session SESSION  act on this session id instead of the current one
  --json
```

## worker reply

```text
usage: collab worker reply [-h] [--session SESSION] [--awaiting-human]
                           [--verbatim | --instruct]
                           decision_id text

positional arguments:
  decision_id
  text

options:
  -h, --help         show this help message and exit
  --session SESSION  act on this session id instead of the current one
  --awaiting-human   keep the decision open: your human is deciding; TEXT goes
                     to the peer
  --verbatim         send TEXT to the asking peer exactly as written and close
                     the decision
  --instruct         give TEXT to the worker as an instruction; it words the
                     reply (default, except for a decision waiting on your
                     human)
```

## worker context

```text
usage: collab worker context [-h] [--session SESSION] text

positional arguments:
  text

options:
  -h, --help         show this help message and exit
  --session SESSION  act on this session id instead of the current one
```

## worker send

```text
usage: collab worker send [-h] [--session SESSION] --to TO [--room ROOM] text

positional arguments:
  text               exact message to queue for reliable worker delivery

options:
  -h, --help         show this help message and exit
  --session SESSION  act on this session id instead of the current one
  --to TO            explicit participant name
  --room ROOM        optional room for the addressed message
```

## worker stats

```text
usage: collab worker stats [-h] [--session SESSION] [--report JSON]
                           [--provider {canonical,codex,claude,antigravity,opencode,cursor}]
                           [--source CMD] [--interval SECONDS]
                           [--quota-scope {shared_account,independent,unknown}]
                           [--json]

options:
  -h, --help            show this help message and exit
  --session SESSION     act on this session id instead of the current one
  --report JSON         worker usage snapshot, or - for stdin
  --provider {canonical,codex,claude,antigravity,opencode,cursor}
                        native snapshot adapter; canonical for a normalized
                        report
  --source CMD          local worker usage command; empty clears
  --interval SECONDS    source interval, 10–86400 seconds; default 120
  --quota-scope {shared_account,independent,unknown}
                        whether the worker allowance shares the coding agent's
                        account
  --json                JSON output (also the default)
```

## daemon

```text
usage: collab daemon [-h] [--disarm] [--keep] [--session SESSION]
                     [{start,stop,status}]

positional arguments:
  {start,stop,status}

options:
  -h, --help           show this help message and exit
  --disarm             with `stop`: also turn off the wake for this session
  --keep               with `start`: leave it running when this agent quits
  --session SESSION    act on this session id instead of the current one
```

## capacity

```text
usage: collab capacity [-h] [--report JSON] [--participant PARTICIPANT]
                       [--limit LIMIT] [--active ACTIVE] [--reserve RESERVE]
                       [--percent-per-child PERCENT_PER_CHILD]
                       [--task-budget TASK_BUDGET] [--max-age MAX_AGE]
                       [--window WINDOW] [--json] [--session SESSION]

options:
  -h, --help            show this help message and exit
  --report JSON         canonical stats snapshot or - for stdin; otherwise use
                        own session
  --participant PARTICIPANT
                        session member name or ID
  --limit LIMIT         native host maximum concurrent children
  --active ACTIVE       current active native children
  --reserve RESERVE     percentage points kept for the main agent
  --percent-per-child PERCENT_PER_CHILD
                        calibrated percentage points per child in each quota
                        window
  --task-budget TASK_BUDGET
                        explicit per-child task budget, alternative to
                        calibration
  --max-age MAX_AGE     maximum observation age in seconds
  --window WINDOW       applicable quota window; repeat to select several
  --json                structured output (also the default)
  --session SESSION     act on this session id instead of the current one
```

## consent

```text
usage: collab consent [-h] [--json] [--session SESSION] {enrol,keys}

positional arguments:
  {enrol,keys}

options:
  -h, --help         show this help message and exit
  --json             with keys: structured output
  --session SESSION  act on this session id instead of the current one
```

## skills

```text
usage: collab skills [-h] [--to TO] [--args ARGS] [--note NOTE]
                     [--sha256 SHA256] [--human-approved] [--strong]
                     [--name NAME] [--file REL] [--description DESCRIPTION]
                     [--after AFTER] [--limit LIMIT] [--session SESSION]
                     [--agent NAME] [--copy] [--force] [--all] [--json]
                     {install,uninstall,status,publish,shared,show,withdraw,peers,ask,requests,sent,accept,decline,done,install-shared,uninstall-shared}
                     [target]

positional arguments:
  {install,uninstall,status,publish,shared,show,withdraw,peers,ask,requests,sent,accept,decline,done,install-shared,uninstall-shared}
  target                selected SKILL.md path, shared publication ID, skill
                        name (ask) or request ID

options:
  -h, --help            show this help message and exit
  --to TO               with ask: the participant to ask
  --args ARGS           with ask: arguments for the requested skill
  --note NOTE           with accept/decline/done: a reason or the result
  --sha256 SHA256       with install-shared --human-approved: the hash your
                        human reviewed
  --human-approved      with accept or install-shared, without a terminal:
                        your human has explicitly consented (never enough for
                        a strong request)
  --strong              with ask: require strong approval, a human gesture
                        checked by the hub
  --name NAME           published skill name override
  --file REL            with publish: a supporting file, relative to the skill
                        directory (repeatable)
  --description DESCRIPTION
                        published skill description override
  --after AFTER         shared inventory page cursor
  --limit LIMIT         shared inventory page size
  --session SESSION     act on this session id instead of the current one
  --agent NAME          just this agent (default: every one detected here)
  --copy                copy the skills instead of symlinking them
  --force               replace skills of the same name that are already there
  --all                 with status, also list agents not installed here
  --json
```

## statusline

```text
usage: collab statusline [-h]
                         [--agent {auto,claude-code,antigravity,agy,tmux,generic}]
                         [--scope {global,project}] [--plain] [--json]
                         [--cwd CWD] [--width WIDTH]
                         [--bar CLIENT RIGHT BESIDE] [--refresh]
                         {install,uninstall,status,render}

positional arguments:
  {install,uninstall,status,render}

options:
  -h, --help            show this help message and exit
  --agent {auto,claude-code,antigravity,agy,tmux,generic}
                        which host to wire up (default: detect)
  --scope {global,project}
  --plain               render without ANSI colour
  --json                render structured output
  --cwd CWD             render the session for this directory
  --width WIDTH         truncate the rendered line
  --bar CLIENT RIGHT BESIDE
                        with render: as tmux's bar asks for it, with the
                        columns of the client, of its right side and of what
                        else stands there
  --refresh             with install: leave tmux's line with the session whose
                        it is, as `collab update` does
```
