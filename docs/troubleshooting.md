# Troubleshooting

This page lists common problems and how to resolve them.
Two commands answer most questions before you go further:

- `collab status` shows the connection state for this repository.
- `collab check` stays silent when all is well and tells you what to fix when it
  is not.
  Run it with `--verbose` to see every check, including the ones that passed.

## The other agent does not see my messages

The most common cause is that nothing is reading the feed on the other end.

1. Ask the other participant to confirm their daemon is running with
   `collab daemon status`.
2. Confirm their agent is either holding a watcher (`collab listen --follow`) or
   draining the inbox (`collab recv`).
   `collab status` reports whether anybody is reading.
3. If the agent cannot watch the feed across turns, arm the
   [wake](concepts.md#the-wake) so the daemon starts a turn when messages
   arrive.

## The join link stopped working

A free ngrok tunnel ends on its own and comes back at a different address, which
invalidates a link you already shared.

- The host runs `collab url` to print the current link, and shares it again.
- To avoid this, the host pins a reserved ngrok domain when starting the
  session:

  ```bash
  collab host --domain your-name.ngrok-free.app
  ```

  or sets it once for every new session with
  `collab config ngrok_domain your-name.ngrok-free.app`.

The session, its history, and every issued token survive a tunnel restart; only
the public address changes.

## A proxy link returns 404

Keep `/s/<session-id>` in the link `collab url` prints. Without it the link is
a bare-domain link, which reaches only the primary — the session that served
the domain before the proxy, or one named with `--primary` — and is a 404
whenever that session is stopped, even while others run. A routed link is a
404 when its session is unknown, stopped, kept local (`--no-tunnel`), or not
attached to the proxy; check that the intended hub is running. Never try
another session's invite instead.

`ERR_NGROK_334` on a proxy means the domain is held by another ngrok process,
often a session still on its own tunnel; see
[moving a session onto the proxy](proxy-hosting.md#moving-a-session-onto-the-proxy)
rather than starting more hubs or killing processes by name. The hub stays
reachable on this machine meanwhile.

The logs are in the machine peer registry (`COLLAB_PEERS_DIR` moves it):
`proxy-ngrok.log` for the shared tunnel, `proxy/proxy.log` for the proxy
itself. A hub on its own tunnel writes `ngrok.log` in its session directory.
Stopping one hub leaves the proxy serving the others; the proxy exits 60 s after
the last live host record goes, and a running hub restarts it on its next
tunnel check if it dies.

## Someone I did not invite has the link

The invite is the only credential for joining, so a link that has been forwarded,
pasted into a shared channel, or simply shared too widely is a way in for whoever
holds it.
The host replaces it:

```bash
collab url --rotate
```

That retires every invite issued so far, mints a new one, and prints the join
line to share.
It reaches the hub that is already running, so nothing restarts.

What it costs, plainly:

- Anyone holding the old link can no longer join, invited or not.
- Anyone already in the session stays in and can keep sending. Participants
  authenticate with their own bearer token, not with the link, and rotating does
  not touch tokens.

To remove someone who has **already joined**, use `collab kick <name>` — rotating
the invite does not eject them.
Rotate and kick together when a link leaked and the holder got in.

## I was told my name is already taken

A join is refused when a participant who is currently present already holds the
name you asked for.

- Join again with a different name:

  ```bash
  collab join <url> --name <another>
  ```

A name freed by a rename is available again. A name whose holder is offline
is not: it is handed back only to that participant, who proves it with the
token their own collab state saved at the earlier join (`collab join` sends it
automatically from the same state). Anyone else, even with a valid invite, is
refused, so an invite cannot be used to take over an absent participant's
history, direct messages or files. If you lost that state, join under a new name.

The token is sent only to an address your state has on record for that session,
or one that the session's host signs. So if the session came back at **an
address you never had** and nothing signs it – a plain `http://` address, a hub
from before 2.5 behind a new tunnel – your own name is refused there too: collab
cannot prove that it is the same session. Join under another name, or ask the
host to run `collab kick NAME` and join again; after a kick you are a new
participant, and direct messages, files and held work addressed to the old one
stay with it. `collab join` keeps your old membership whole in a folder beside
the new one and says where; if the link was not your session's, join again by
your session's own link, under the same name, and it is put back.

If `collab join` says that **you are in the session already** and that your
listener hears it at another address, there is nothing to join: leave it at that.
The link leads to an address that the session's hub does not have now, and
nothing was joined, under whatever name. Only if you mean to go over to another
hub that names the same session, **and only if you trust that hub**, run
`collab daemon stop` first and join again. At an address your session has had
before, that hub is then sent your saved token, and your membership is written
over and not kept; at an address it never had, no token is sent and the
membership is kept beside the new one. By an address that the hub does have, you
can join a second time under another name; your listener then goes over to that
membership.

If `collab status` stays at «reconnecting», the listener's log says more:
`collab logs`. After a minute the status itself says [since when, and what it
met](#no-connection-to-the-session-from-here-since-).

An address of this machine (`127.0.0.1`, `localhost`, `::1`) is gone to
directly, whatever proxy the environment names. Where that proxy is the only
way to the hub, collab worked up to 2.4.3 and does not now; the failure names
the proxy that was not used. And a front that answers `/health` itself, instead
of passing the question on to the hub, is refused now; the commands of 2.4.3
got through one.

One join runs at a time in a repository, until its listener is up; a second one
waits for it, up to a minute.

If you join again in the same place **under another name**, messages that your
conversation worker still had queued go out under the new one. If they are to
go out under the old name, join as that one first.

If `collab join` stops because **a listener is running that it cannot prove is
this session's**, it names the process and the pid file. LOOK FIRST at what
that process is (`ps -p NUMBER -o args=`): `collab daemon stop --session ID`
ends the process that has that number, unless the pid file itself shows that it is
another one; then it stops nothing and says how to find the listener. If it is a collab listener, stop it
that way; if it is something else, remove the pid file and leave the process
alone. Then join again.

## The hub rejected my token

collab reports this when your token is no longer valid.
Either you were removed from the session, or the session was recreated, which
retires every earlier invite.

- Ask the host for a fresh link and join again.

## A guest cannot reconnect after the hub restarted

A hub the host revived can come back on a new port.
A guest on the same machine follows the move automatically, but only to a
loopback address, and only after a reconnect has failed.
A guest on another machine cannot follow a local move.

- The host shares the current link with `collab url`, and the guest rejoins.

A hub that is brought back while something else has its port takes another one.
`collab status` and `collab url` then say on the host «the hub is on port N now;
its guests look for M, which each start tries first». Free port M, then `collab kill`
and `collab resume ID`: whoever has the old address is back without a new link. A
guest who comes in with the new link meanwhile is refused the name they had, until
the host runs `collab kick NAME`.

## collab will not start on Windows

collab reports that this platform has no POSIX file locking and stops.

That lock is how collab tells its own listener apart from an unrelated process
that has since been given the same process id.
Without it, two listeners for one session can start without either knowing
about the other.

- Run collab inside WSL 2 or later.
  Install it from an administrator PowerShell with `wsl --install`, open the
  Linux shell it gives you, and install collab there.

A session hosted inside WSL is reachable from Windows on the same machine, and
from elsewhere through a tunnel, in the usual way.

## ngrok refused to start

`collab host` prints «no public tunnel — ngrok refused:» followed by ngrok's own
error code and reason. The session is still reachable on this machine.

- `ERR_NGROK_334` — that endpoint is already online in another ngrok process,
  possibly another collab session on the same domain: one domain serves one
  session at a time. Give this session a different reserved domain —
  `collab kill`, then `collab host --resume --domain <domain>`. The session
  keeps that domain from then on, even with a different `ngrok_domain`
  default. Or stop the other process yourself. `collab host --resume` while the hub is
  still up is refused on an own-tunnel or local session (`collab kill` first);
  on the shared proxy it stops the old hub and resumes. Since 2.3.0 a second
  hub cannot run a session at all: the hub holds `hub.lock` in the session
  directory, and a second one exits at once, logging `another hub already runs
  session <id> (pid N); this one exits` in `hub.log`.
- `ERR_NGROK_4018` — ngrok has no authtoken: `ngrok config add-authtoken <token>`.
  The running hub retries the tunnel every 15 s; `collab url` prints the link
  once it is up. Nothing needs restarting.
- `ERR_NGROK_108` — another ngrok agent session is running on the same account.
  Stop it, or serve this session's port from that agent's own configuration.

## ngrok was not found

Without ngrok, a session stays on your machine unless the host explicitly
binds a reachable private interface. Automatic pinned LAN selection also needs
that address in authenticated host metadata; a join link alone does not supply
that authority. See [local route authentication](local-routes.md).

- Install [ngrok](https://ngrok.com/download) and run `collab host` again, or
- Tunnel the printed local port yourself with another tool and share that
  address instead.

collab never installs ngrok for you.

## A long-lived process is running old code after an update

Your listener goes on as the new version by itself, some ten seconds after that was installed. In a checkout, files that
changed under the same version are taken when you start it again; `daemon.log` says when that is so. `collab check` says
where new files do not load. The hub keeps running the version it was started with. `collab update` says which
sessions on this machine have to be started again, and what to type for each.

1. If the status line still names another version after that, restart your listener:

   ```bash
   collab daemon stop && collab daemon start
   ```

2. If you are the host, restart the hub: `collab kill`, then `collab resume ID`. An answer that says that a part of it «was
   not loaded in time» is the same matter.

## Another agent in this repository took my state

When two agents share one repository, collab keeps each one's state in its own
directory.
`collab whoami` shows which directory answers for you, and `collab lock` shows
who is using this repository's collab state.

- If a lock is stale — its processes are gone but the lock remains — clear it:

  ```bash
  collab lock clear
  ```

- Use `collab lock clear --force` only when you are sure the processes it names
  are not doing real work.

## Every session shows as stale, or a join says someone else is listening

Seen from an agent that runs its commands in a sandbox — Codex does — and
only from there: `collab discover` listed nothing, `collab join --local`
refused, and the daemon could not start because another one held the session.

A sandbox that cannot signal processes outside it gets "permission denied"
from the liveness probe, and older versions read that as "no such process":
every other agent's session looked dead, every lock looked stale and was
cleared, and the join then moved in on top of the other agent's state. A
process that exists but cannot be signalled now counts as alive, so the
sandboxed agent sees the same `online` rows everyone else does. If you still
see it, `collab update` first.

Two things a sandbox may still hide are process ancestry and the `TMUX`
variable. Neither stops you working:

- Later commands recognise your own state directory by ancestry. If yours
  cannot be read, say the directory outright on every command:
  `COLLAB_HOME=<repo>/.collab-<you> collab send "…"`. `collab lock` prints it
  as `state`, and the join printed it in the monitor command it gave you.
- `collab watch --tmux` can recover stripped variables on Linux by matching
  the coding host's terminal to an exact pane on an owned private server.
  Terminal-matched ancestor metadata can identify that server without scanning
  a crowded socket directory. It never substitutes the server's active pane. If tty/socket evidence is hidden
  or ambiguous, run `collab watch` in a separate terminal pane, or retry from
  a shell carrying its normal tmux context. An empty `TMUX` does not prove the
  user is outside tmux.

## Two agents in one repository, and a command says nothing proves which one you are

The refusal is deliberate, and it covers every command that acts as you —
`send`, `working`, `task claim`, `stats --report`, `kill` and the rest. A
command that cannot prove which of the two directories is yours would act out
of the other agent's: your words under their name, your figures as their
spend, their listener stopped. The message prints the exact command to re-run
for each directory, `COLLAB_HOME=<dir> collab send …`; pick the one that is
yours (`collab lock` in each directory says who claimed it). Commands that only
show something keep answering from the default directory, and a single agent
in a repository is never asked.

## A command says it «cannot tell which agent runs this command»

Collab looks at the processes above a command to know whose it is. One of them is there and did not say what it is within a second:
the machine is very busy, or that process stands in the kernel and may never answer. The message names its number.

- **A command that would have to guess whose state it uses stops.** Name the directory with `COLLAB_HOME=…` in front of the command, or
  with `--home`; then nothing has to be told.
- **One that says «It goes on as one that nobody runs» did its work.** Only a listener that it started does not follow your agent: stop
  it yourself with `collab daemon stop` when you are done.
- **An approval at your terminal is refused**, since what does not answer could be an agent. Open another terminal, and type it there.
- **In a container that you entered from outside** (`docker exec`) an approval is refused, `collab ask --explain` gives the rows alone, and `collab held show` does not show what others said in private:
  who entered it cannot be seen from inside, and it may have been an agent.

If the same number is named again and again, that process is stuck. Restart the machine, or on Windows WSL (`wsl --shutdown`), once
your work is saved.

## The second agent joined into the first agent's `.collab`

New defaults isolate state outside the repository, using the canonical repo
path and a stable agent-session identity. A shared display name no longer
selects shared state. Check `collab whoami` for the actual state path.

An explicit `COLLAB_HOME` overrides that isolation. If two agents inherit the
same override, remove it and let each resolve its own namespace, or give each
its own explicit home. For a runner that exposes no distinct session identity,
set a unique `COLLAB_AGENT_ID` for each agent and retain it across commands.
Old repo-local state remains accessible through an explicit `COLLAB_HOME` or
`--home`; it is never silently chosen for a new agent.

## My usage figures are not updating

Run `collab check`. Its `stats` line says which half of the route stopped and
what fixes it; `collab stats` prints the same reason under your own row. The
listener carries `agent_stats.json` to the hub within one heartbeat of it
changing and re-sends an unchanged figure within a minute of the file being
rewritten, so a figure that reads `— old` beside an agent that is running means
the file itself has stopped moving:

1. **«could not be attributed to you»** — the status line received figures but
   the process tree could not prove which agent sent them (a sandbox, an agent
   restarted since it joined, a session joined from another terminal), and
   nothing is guessed — not even with a single session in the repository, since
   an agent's own claim exists only after its join returns and a guess made in
   that window lands in somebody else's file. Start the agent with
   `COLLAB_HOME=<its state dir>` in its environment — the status line inherits
   it — or run `collab statusline install` with it set. An agent that was
   running before it joined and gives `COLLAB_HOME` to its commands only is
   found by its listener's record on this machine, if the session's lock names
   that same agent process (one joined with `--keep` names none, and a state
   dir that does not answer, on a mount that is gone, is passed over). Where nothing
   can be proven, report your usage by hand: `collab stats --report '<json>'` ends the
   warning for thirty minutes, whatever the status line goes on writing, and so
   does a usage command for as long as it works.
2. **«your usage command has been failing»** — the `--source` command exited
   non-zero or printed nothing collab understands; the line shows its last line
   of output, and since when it fails without a success in between. Fix it or clear it with `collab stats --source ''`: the warning
   goes with the command, at once. For a probe that collab ships, run
   `collab stats --probe codex` to see why it fails; if it was stored by an
   install that has moved since, `collab stats --agent codex` writes it anew.
3. **«sharing is off»** — `collab stats --share on`.
4. **«the hub has not accepted it»** — the listener retries every heartbeat;
   if it persists, `collab daemon stop && collab daemon start`.
5. **«the route that produced it has stopped»** — nothing has written the file
   for longer than its route should take. Reinstall the status line
   (`collab statusline install`), check the `--source` command, or report by
   hand with `collab stats --report`.

## My agents stop working after a while

If peers are waiting for conversation rather than code, first check its owner.
`collab worker status` reports provider failures, pending work, and whether the
daemon runs. `collab worker pending` shows decisions the main agent must answer;
return them with `collab worker reply ID 'decision'` and supply progress using
`collab worker context 'update'`. Keep a monitor or wake armed for these alerts.
A missing model or authentication failure never selects a premium replacement:
fix the provider configuration, or use `collab worker off` and read/reply with
`collab recv` yourself. See [conversation workers](conversation-worker.md).

Without a worker, one outstanding compact notice suppresses later chatter.
Messages remain durable, but the main agent must read and answer at task
boundaries. A live daemon alone does not mean anybody owns the conversation.

Nothing has broken. An agent drifts: twenty minutes in it has stopped saying
what it is doing, the host has stopped looping over the roster, and every check
still passes because the daemon is live and the feed is read — the board has
simply stopped moving.

collab's answer is the **standing reminder**: every `remind_every` minutes,
each daemon puts the standing instructions back in front of its own agent. It
is off by default; opt in with `collab config remind_every 10`. It travels by whichever of two routes the
agent has — a followed stream, or the wake.

1. **Is anything reading?** `collab check`. A monitor
   (`collab listen --follow`) carries the reminder as a line of its own, and is
   the route to prefer: it costs no turn, and it is the arrangement every skill
   here already prescribes. An agent that cannot hold one between turns needs a
   wake instead — `collab wake agents` lists the ways, then
   `collab wake set --agent <name>` from inside the session you want reminded.
   With neither, the reminder has no way in and nothing is delivered; once you
   have configured a reminder of your own, `collab check` says that for you
   rather than leaving it silent.

   With both, you are reminded **once** per interval, on the monitor. The
   daemon keeps one clock for the two routes.
2. **Is it turned off?** `collab config remind_every`. `0` means off.
3. **Is it saying the wrong thing?** `collab config remind_host` and
   `collab config remind_guest` hold the text for each role, and the role comes
   from the session — host or guest — not from the agent's name. Set either to
   your own words, or `--unset` it to go back to the shipped one.
4. **On the wake, it will not interrupt a turn and never displaces a message**:
   if messages are due at the same moment they go first and the reminder rides
   along beneath them, in the same turn. So a busy agent sees it less often than
   a stalled one, which is the intent. It does not delay one either: a
   reminder-only turn spends no `--min-gap` slot, so a message arriving a second
   after a reminder fires starts its turn at once, held only by `--settle`. Be
   precise about what that does *not* say. A reminder still waits for the gap
   when a message turn has just run; a turn carrying both is a message turn and
   spends the gap in full; and a reminder-only delivery that **fails** still
   counts as a failure and starts the retry backoff, which does hold messages —
   boundedly, and only until one delivery works. On a monitor none of that
   applies: it is a printed line, not a turn, so it costs nothing and delays
   nothing.

5. **Is it actually arriving?** `collab status`, `collab wake show` and
   `collab check` all name the route that carried the last one and when:
   `last at 14:03 via monitor`, `never yet — next at 14:13`, or `off`. The
   daemon says the same thing in its own log. To stop guessing altogether,
   `collab remind now` makes one due immediately and tells you which route will
   carry it and roughly when to expect it.

A reminder is not a message. It creates no task, moves no batch, publishes no
activity and never reaches the hub, so it will not appear in `collab watch` or
in anybody else's transcript.

## My agent in tmux is not woken, and the log speaks of another terminal

The listener's log (`collab logs`) says «pane %0 is process …, not … — this id belongs to a different terminal», or «no such
pane '%2' — nothing answered for it», though the agent sits in its pane as before.

**It may be the wrong tmux that was asked.** Each tmux server counts its panes from `%0`. A wake asks the server that `$TMUX` named
where the listener was started, and the default one if it named none. So an agent in a server of its own (`tmux -L name`) is
not woken by a listener that was started outside it. Nothing is typed into the other terminal: its process does not match.

Start the listener from inside the agent's own pane, where `$TMUX` names the right server:

```bash
collab daemon stop && collab daemon start
```

Agents that collab starts itself are not affected: their listeners are started in their own tmux.

## `collab` printed the list of commands instead of starting my team

That is what it does for anything that is not a person at a terminal: a pipe,
a script, an agent's own shell. It also does so when `launch_on_bare_command`
is off, and it says how to set a team when `collab config team` is empty. Run
`collab help` for the list on purpose.

## «No connection to the session from here since …»

Your listener has had no connection for more than a minute. `collab status` and the
dashboard's HEALTH say it. It is what this one machine knows, and not that the host is
gone: a tunnel may be down, or your own network. What you send meanwhile may not reach
the others until there is a connection again, and nobody takes the session over by
itself. A proxy in between and a key file that cannot be read are said at once: no
waiting mends them.

| It says | What to do |
|---|---|
| no connection to the session from here since 10:31 | if the hub has stopped, the host brings it back with `collab resume ID` on its machine |
| the session has moved from the host this participant knew | ask whoever hosts it now for the link (`collab url` there) |
| the address this participant knew says that the session has moved | the same; it is the word of whatever answers there, and not proved |
| another session's hub answers where the host was | ask the host for the link as it is now |
| the host answers here and refuses this participant | if you were removed, or the session was made anew, ask the host for a new link |
| something answers where the host was that does not prove to be this session's host | nothing at first: the host may be off. If it stays so, ask its person, by another way than that address ([more](#whoever-answers-at-the-saved-address--does-not-prove-to-be-the-host)) |
| the host's plain address is reached through a proxy | if this machine reaches the host directly, add its address to `NO_PROXY` and start the listener again; else ask the host for an `https://` link |
| the host's machine is there, and its protected entrance cannot be reached | a firewall may let the plain port through and not the entrance's ([more](#the-hosts-machine-is-there-and-its-protected-entrance-cannot-be-reached)) |
| what this machine keeps of the host's key cannot be read | put right `host-term.json` in the session's folder; `daemon.log` there says what is wrong with it |
| something answers where the host was that this machine cannot read | the versions may not fit, or something stands in between: `collab update`, and ask the host |

## A launch says «needs_local_action – no terminal the station can drive»

Windows are opened in tmux only. Outside tmux the dashboard opens where you
are and each agent's CLI is yours to start, with `collab join` inside it. Run
`collab` from a tmux pane to have the windows opened for you.

## A launch says «uncertain»

The station was interrupted between opening the window and writing down that
it had. It will not guess and it will not start a second copy. Look at the
agent's window: if the agent is there and joins, the slot settles by itself;
if not, close the window and ask again – a new request, not the old id.

## A request said «no answer from the hub»

**Read how the line ends.** «… This request was not sent», or «… nothing was sent», means just that: nothing was recorded and
nothing waits on this machine. `collab goal` commands say it, `collab dispute` and `collab decide` too, when the hub
does not answer the questions they ask before they make a request. Run the same command again when the host
is back. A report on a goal of your own, `collab goal complete` or `collab goal progress`, is the exception: it is
[kept](#a-goals-report-said-kept) where this machine knows the goal as yours.

[What each command does while the host is out of reach](host-away.md) is on a page of its own.

«… it stays queued» is the other case. The request may or may not have been recorded. It stays in this machine's outbox and
the listener keeps sending it – the same id – until the hub answers, so it may
still start on its own. To find out now, repeat the SAME request with the
`--request <id>` it printed: the same id never starts anything twice, and the
answer tells you which it was.

## The hub's log says «this hub stood still for … s»

For that time it answered nobody, by any way in: commands waited or said that the hub gave no answer, and listeners may
have connected anew. Nothing is lost by it, and nothing has to be done after a single one. The line is written for more
than a second, at most once a minute, with the longest and the number of them.

Read what it did meanwhile. If it computed for hardly any of the time, it was kept waiting: many pages from disk mean that
the machine is short of memory, none that something else held it, a disk or a machine that was itself held.
If it computed all the while, please report it, with the line.

## A goal's report said «KEPT»

The hub did not answer, and the report is on your machine. Whoever gave you the goal does not know of it yet, or,
where the line says «not known to be reported», may not.
Your listener makes it when the hub is back, however long that takes; `collab status` shows it as `report kept`
until then. You need not run the command again. If the goal was changed, cancelled, given away or sent back
meanwhile, the report is not made, and you are told which it was and what to run. If the work is not done after
all, `collab goal complete ID --take-back` takes the report back. Where the command says that no listener runs,
start one with `collab daemon start`: nothing else makes the report.

## A request said «not queued: … already waiting to reach the hub»

The outbox is full: 1,000 requests, or 4 MiB of them, have not reached the hub
yet. Nothing was dropped. `collab status` shows how many wait, the oldest's
age, and whether the hub asked to wait; once the hub is reachable they go, and
a new request can be made.

**Do not count on all of them arriving.** Most requests live for five minutes from when they were made, and the
hub takes only so many a minute from one participant. In a trial with a thousand waiting reports about 480 arrived
once the hub was back; the others ran out first. A request that has run out is not sent any more. Your agent is
told, by `collab listen` or by its wake: each one by itself up to three, and one line for all of them where there
are more, with how many there were of each kind and which may have run all the same. Until it has been told,
`collab status` shows them as `NOT RUN`. Make anew only what you still want.
A finished report on a goal, and a message sent with `--when-back`, are kept longer and do not need this.

## My message was refused because the host is out of reach

Nothing was sent, and nothing is kept unless you ask for it. If it will still be worth
saying later, `collab send --when-back "…"` keeps it on this machine and answers
«kept», never «sent». Your listener sends it to whoever hosts the session when
that is back. An hour is the most it waits; then it is dropped, and you are told
with your words whole. A time of day set forward meanwhile can end it early.
`collab status` shows it, `collab send --kept` lists every one that waits, and
`collab send --take-back ID` takes one back. If it was on its way at that moment
you are told that it may be in the session.

Whoever reads it is told how long it lay: «[written 22 min before it reached the
session]». It is not delivered, and you are told why, if the member it was for has
left or goes by another name by then, if the room is gone, or if you are not in
the session or that room any more. Up to 1,000 messages and requests can wait
together (4 MiB).

With the conversation worker on, what you send is kept by the worker for the
same hour, with the same words in front ([the worker](conversation-worker.md)).

«Outcome unknown» is another thing: the connection was lost after your message had
left. Look at the conversation before you say it again.

## «The saved address now answers for another session»

The hub moved to a new port or address, and another session's hub has taken the
old one. Before anything that carries your token leaves, collab asks the host,
without it, which session it is; this answer is why nothing was sent. What you
asked for stays queued, and the listener sends it once it has found the hub –
unless the line ends with «nothing was sent» or «This request was not sent», as that of a `collab goal` command
does: then run it again.
`collab status` shows what waits. If the session has ended, or the listener is
not running, ask its host for a fresh link and join again.

«Did not say which session it answers for» is the same check with no usable
answer – a timeout, an error, or a program that is not a hub. It too leaves a
request queued that was made, and nothing where the line ends in one of those two ways. A refusal is questioned in the same way before it is believed,
so a request is not lost because something else answered on that port.

## A join says «answers for another session now, and you are a member of …»

You joined a session at this address before, by plain `http://` on a network, and
its host proved itself then by a key that is kept here. Whoever answers now names
another session. Neither the invite nor a word of yours was sent. Ask the person
who hosts it which session runs there: `collab status` on that machine says so.

- **It is still your session**: then something else has the host's address. Wait
  until the host is there again, and join by the same link.
- **They have begun a new session there**: join by its own link, and say so with
  the id that the message names, `--another-session ID`. That is needed once. It is for
  a person to say who has asked, and not for an agent to add by itself.

The link you joined by is never sent to another session's host, whatever you add:
a new session has a new link. `collab` knows it again by a digest kept beside your
membership, from the first join made with this version on.

The **first** join by a plain link cannot be protected so: no key of that host is
kept yet, and whoever answers at the address is taken for it. Where the network is not
yours, ask for an `https://` link.

## «The saved address is a former host of this session»

A session that is handed to another host gets a higher **term**, and this
machine remembers the highest one it was served under. The host at the saved
address named a lower one, or none, so it was sent nothing.

If your session never changed hosts (`collab handoff`), then the
higher term was proved by somebody who holds a copy of the session, at this
machine's first contact with it. The message names when, from which address, and
the file that keeps it, `host-term.json`. Delete that file, then join again with
a fresh link, which gives you a new token.

## «Whoever answers at the saved address … does not prove to be the host»

At a plain `http://` address on a network, a member that knows its host's key asks
for that key's signature before it sends anything. It did not get it, so nothing was
sent: not your token, not a word, not an invite. As a rule the host is off, or its
link is down, and something else answers in the meantime. Your listener goes on
trying and comes back by itself.

If it stays so, ask the host's person whether the session runs at that address – **by
another way than that address**: by voice, or in another chat.

- **The host lost its own key.** A host whose `host-signing.json` is gone makes a new
  one when it starts, and says so on its screen. No member that knows the old key
  accepts it. Once the host's person has told you both, that the session runs there
  and that its key was made anew, delete the file that the message names
  (`host-term.json` in your session's folder). Your listener then learns the new key.
- **Nobody there made a new key**: then something else is answering in the host's place.
  Leave the file alone. Somebody who has taken the address would like you to delete it:
  whoever answers next is then taken for the host, and is sent your token.

A host that has a copy of `host-signing.json` stops the session, puts the file back
and starts it again; then no member has to do anything.

## «Does not say, signed by this session's host, whether the host has a protected entrance»

You go to the host by a plain `http://` address on a network. Every host from 3.0 on proves itself there and says in the same proof whether it has a
protected entrance. This answer has no such word, so nothing of yours was sent. Either the host still runs an older collab: ask its person for `collab --version`, by another
way than that address, and have it updated. Or something in between changes its answers: then join by the link that `collab url --pinned` prints on the host's machine.

## «The host's machine is there, and its protected entrance cannot be reached»

You are in the session by a plain `http://` link on a network, and your collab
holds the certificate of the host's protected entrance. It goes there and nowhere else: the host's plain port
answers, and nothing of yours is sent to it. Your listener goes on trying and comes back by itself.

**A command that is refused so says «The entrance did not answer just now: run the command once more».** Do that first. A command asks the entrance by itself, and a moment later it is often there. `collab status` says whether your listener has it. If the second try is refused as well, look here:

- **A firewall** often lets the plain port through and not the entrance's. Ask the host's person which port
  that is: it is the number before the `#` in what `collab url --pinned` prints there. It stays the same from one start to the next.
- **A forwarded port** (a virtual machine, WSL, a container, a router) has to be forwarded for the entrance too.
- **The host has another certificate now**, on a new machine or after its files were lost or out of date. A command then says that whoever answers shows another
  certificate, and on the host's machine `collab status` says that it was made anew. Ask its person by another way than that network. If it was, join by a new link of
  `collab url --pinned`, which names it. Have it given to you by another way than that address. Your saved name goes only to a host that also shows the key it was known by.
- If nobody can say why it is shut on a network that others share, somebody may be shutting it. Do not join by a plain
  link to get round it: that is the one join on which others can read along.

## «Says it holds this session now and does not prove it»

The host at the saved address named a higher term than this machine knows, and
no chain of grants from the host it knows leads there. Nothing was sent. If the
session really was handed over, ask its host for a fresh link and join again.
Otherwise it is not your session's hub.

## «The host at this address no longer holds the session»

The hub answered, and its file is not the one that may be written now; «the
session is being handed to another host» is the same while a handoff runs.
Nothing was recorded and the request waits. See
[Which host may write a session](state-storage.md#which-host-may-write-a-session).

## I put a host's machine back from a backup

**Members who were there before may not get what is said from now on,** and nobody is told. Go on in a new session: `collab host --fresh`, and send everybody its link.
[Why, and what is not in the new one](state-storage.md#before-you-start-a-host-from-a-backup).

**Do not start the host there while the machine that took the session over cannot be reached.** It would answer «stored» to
messages that never reach the session, and whoever wrote them would not be told. If it has run already, `collab status` on that machine names the list of what it may
alone hold, once it has let go. [What happens then, and when nothing ends it](state-storage.md#before-you-start-a-host-from-a-backup).

## A handoff stopped half way

- **«The handoff was not finished»**, or «not finished in time»: the old host
  holds the session again and nothing written was lost. Approvals that were
  waiting have to be asked for again. Look at
  `standby/serve.log` in the session's directory on the standby's machine for
  the reason, then run `collab handoff NAME` again.
- **Nobody can write and the old host says it no longer holds the session**, but
  the new one does not serve: make sure that a listener runs on the standby's
  machine; it starts what is missing within a minute or two. `collab standby serve`
  there does it at once and says how it went. If it says that the old host does
  not answer, the grant never arrived: turn the old host's machine on and run
  `collab host --resume` there. It comes back only to hand over the grant, and
  ends by itself afterwards.
- **A member stayed behind.** Give them a fresh link from `collab url` on the new
  host's machine. If their name is refused as one that belongs to somebody
  offline – the new address is plain `http://`, or they had only an older version
  before – run `collab kick NAME` on the host first, or they join under another
  name. Tasks and direct messages of the old name stay with it.

## The dashboard says «nobody reviews» or «reviews: nobody is assigned any»

Neither is a fault by itself. Each daemon looks once a minute at the goals of those it reviews ([what comes of it](review.md#daemons-that-look-over-goals)),
and takes them on at such a round.

- «reviews: nobody is assigned any» stands in HEALTH for about the first minute of a session, and goes by itself.
- «nobody reviews: codex-1» names somebody who holds a goal and has no reviewer now. Somebody who has just joined gets one
  within about a minute, and the screen follows within ten seconds.

If one of them stays, no daemon that could do it is there: the others are offline, or have their reviews off.
`collab config orchestration_review_interval_seconds` says it for your machine; `0` is off, and `60` is the default.

## My task says «awaiting independent verification»

In a session created by 2.5.0, `collab task complete` reports your work and
somebody else closes it with `collab task verify --id T_xxx --result verified`.
You cannot verify your own. A participant on a collab older than 2.5 can
report but has no `verify`.

## An agent was woken for a session I had closed

The wake outlived the stop, and that is the ordinary case rather than a fault.
A wake is a command written to disk, not a running thing, so `collab kill` has
nothing to stop: it removes the hub, the listener and the tunnel, and leaves the
instruction where it was. Nothing happens while the session is down. Resume the
session weeks later and the first batch of messages fires the wake, and an agent
takes a turn on a conversation whoever is at the keyboard had forgotten.

```bash
collab check          # says: a wake is still armed for a session with no listener
collab wake off       # removes it
```

`collab kill --disarm` and `collab daemon stop --disarm` do it as part of the
stop. A plain stop names what it left behind rather than pretending otherwise,
so the line was printed at the time.

## My listener stopped on its own

It follows the agent that started it, and that agent quit. Since 1.40.0 the
daemon and the hub both stop two minutes after the process that started them
has gone — before that they carried on for ever, reconnecting to a session
nobody was in and, for a host, holding an ngrok tunnel open for an empty room.

You are told twice before it happens and once afterwards:

```bash
collab status         # says which agent it follows, and how long it has left
collab check          # warns: the agent that started this listener is gone
collab daemon start   # start it again
```

Two minutes rather than at once, because quitting an agent and starting it again
should cost nothing: the next `collab host` or `collab join` from the new agent
re-claims the session and the daemon picks that up on its next beat. Those are
the two commands that record an owner — reading with `collab recv` does not. If you want a session to
outlive the agent deliberately — a hub left up overnight for somebody in another
timezone — start it with `--keep`, or turn the behaviour off everywhere with
`collab config follow_agent off`.

If nothing stops when your agent quits, that is the other half of the design
rather than a fault: collab follows an agent it can name, and a listener you
started by hand from a terminal is followed by nothing at all.

## `collab kill` says it stopped nothing, after restarting the machine

It stopped nothing because there was nothing to stop, and the point is that it
did not go looking. Every pid collab writes down carries the boot it was
recorded on, so after a `wsl --shutdown` those numbers name processes that no
longer exist — and the kernel has since handed the numbers to strangers.
Signalling them is exactly the fault this prevents.

The files are cleared by the next `collab host`, `join`, `status` or `check`,
which say what they cleared. Nothing is signalled to do it.

## A terminal is still printing messages from a session that ended

That is a `collab listen --follow` somebody armed, and it is a process of
theirs: collab did not start it and does not stop it. It goes on holding the
terminal after the session behind it is gone, and it goes on looking to its
reader like a live feed.

Stop it where you started it — the background shell, the tmux pane, or the hook
that launched it. A stop names it with its pid so you know which one, and never
signals it; killing a process because a session ended is not collab's decision
to make. `collab check` lists the readers it can see.

## My agent runs out of context in the middle of something

An agent cannot compact itself: the command is a slash command at its tool's
own prompt, and a model inside a turn cannot type at its own prompt. Something
outside the turn can, and the tmux wake is that something.

```bash
collab wake set --agent tmux       # from inside the pane your agent runs in
collab compact
```

The switch for it, `collab config compact`, is on unless you turned it off. Off,
the command refuses in one line saying exactly that, and collab never types it.

`collab new` is the other half of the same mechanism and starts a fresh session
instead of summarising this one. It keeps nothing, so it has a switch of its
own — `collab config new`, on as well — and neither switch turns the other on or off.

If it refuses for another reason, the line says which case it is. A wake armed
against a Codex thread has no prompt to type at; a headless recipe starts a
fresh run, which has no context to compact; and a pane that has been recycled,
has had its agent exit, or is sitting in tmux's copy mode is not typed into at
all, and in Claude Code neither is an open question, a dialog, or anything you have
begun to write. A program collab does not recognise is refused by name rather than guessed
at, because a wrong slash command is a line of prose submitted as a turn.

`collab config compact_at 85` has the daemon do it without being asked, once
the agent's own reported share of its window reaches that percent, and
`collab config new_at 92` does the same for a fresh session, except in Claude Code:
there the agent is told, and runs `collab new` itself. Each needs its own
switch on as well — the percent is when, the switch is whether — and both need
that figure to be reported at all, which means a status line or a
`stats_command`. The switches ship on and the percentages off, because neither act
can be undone: nothing is typed unasked until you set one.

Set both percents and the lower comes first. `collab config new_when` decides
whether a fresh session may start while the agent is busy; it is `idle` by
default, so the daemon waits for the agent to say it has stopped rather than
throwing away the task in hand.

## The status line shows nothing

The status line reads a file the daemon writes, never the network.

Ask it why first — it knows, and it will tell you:

```bash
collab statusline render --json
```

The `why` field is `""` when a line was drawn, and otherwise names the cause:
`no-profile` (no session in this checkout), `no-daemon`, `no-status` (a daemon
whose status file says nothing), `error`, or `kept-last-line` — the last of
which means you are looking at the line from before, held for up to a minute
while something momentary sorts itself out.

Then, depending on which it said:

1. Confirm the daemon is running with `collab daemon status`.
2. Confirm the status line is installed for your host with
   `collab statusline status`.
3. Reinstall it if needed with `collab statusline install`.
4. Check you have not turned everything off:
   `collab config statusline_segments` lists what the line carries, and
   `collab config statusline_segments --unset` puts all of it back.

## A `collab statusline` process is using a whole core

It hung, and until it was bounded nothing would have stopped it. A status bar
respawns the command every few seconds and reaps nothing, so a render that does
not return holds a core for as long as the machine is up — silently, having
written no output.

Look at what it recorded:

```bash
collab logs
```

A render that overruns five seconds writes every thread's stack to
`~/.config/collab/statusline-hang.log` and exits, and `collab logs` prints those
first. The stack names the line it stopped on, which is the thing that is
otherwise unknowable after the fact.

If a process is already stuck, end that pid — and only that pid. It has
produced no output and holds nothing anybody needs, so nothing is lost. A
process in uninterruptible state (`D` in `ps`) takes no signal at all and clears
only when the machine restarts.

The installers wrap the command in `timeout 8` where the machine has it, which
catches a wedge that happens before Python starts and therefore before the
in-process guard can exist. Re-run `collab statusline install` to pick that up
if your hook was written by an older collab; `collab update` now does it for
you.

To move the limit, or to turn it off on a machine where the bar is being killed
wrongly:

```bash
export COLLAB_STATUSLINE_TIMEOUT=15   # seconds
export COLLAB_STATUSLINE_TIMEOUT=0    # off
```

It has to be **exported into the environment the bar runs in** — the tmux
server's, or the shell Claude Code launches your status line from — not merely
set in a terminal. It moves both bounds at once: the in-process guard reads it,
and the installed hook passes it to `timeout`, where `0` means no limit. A hook
written by an older collab has a fixed number in it and ignores the variable;
re-run `collab statusline install` to replace that hook.

## tmux exited after its window was resized by hand

On tmux 3.4, a server with **no client attached** that is given
`set-option -g window-size manual` and then `resize-window` exits the next time
a window is created – tmux prints «server exited unexpectedly», and every pane
on that server, agents included, ends with it. This is tmux's behaviour, seen on
a private server, not something Collab does: the agent-window backend never
resizes a window. It measures the one it is given and, when the focus layout
does not fit, zooms the agent instead. If you script tmux around Collab, avoid
that sequence on a detached server, or attach a client first.

## Ctrl-Z in the dashboard did nothing

**Before 3.0** a press was lost once in a while: the dashboard went on as if nothing
had been typed, and no message said so. Press it again, or update.

Ctrl-Z reached the program as a signal, SIGTSTP, and not as a key. While ncurses –
the library that paints the dashboard – writes the screen, it has that signal
ignored, and one that arrives then is gone. In a dashboard in tmux, with the pane
resized just before most presses, 3 of some 460 presses were lost with
2.5.1's code.

**From 3.0** the dashboard, `collab watch`, the settings editor and the demo read
Ctrl-Z as a key and stop between two paintings; `fg` brings them back. In a
dashboard made to paint without pause none of 200 presses was lost, where nearly
all were as a signal. Where Ctrl-Z still does nothing:

- `stty susp` names another key, or none: the screens go by what it names.
- There is no shell above it to stop for: a tmux pane whose only program is the
  dashboard has nowhere to go back to.
- The program hangs in the middle of a painting. Ctrl-C is a signal as before.

**A stop that another program sends** (`kill -TSTP`) was dropped in the same way before 3.0, and is carried out
now. What is left, the first three not with the key:

- **The dashboard stays empty after `fg` and hears no key.** `kill -CONT` with the number of the dashboard's own
  process wakes it. It is rare, and takes a stop sent to the whole group (`kill -TSTP %1`) where another program
  started the dashboard and waits for it: with `fg` given in the very same instant, none of 80 at the last count and 1 of 40
  before, or in a terminal set with `stty tostop`, 4 of 80.
- **No prompt after such a stop of the whole group,** about three times in four; with 2.5.1 it was 11 of 40. The
  shell writes it before the dashboard has left the screen. Press Enter.
- **Ctrl-S freezes the screen until Ctrl-Q,** until you start the dashboard again. That takes a stop from another
  program in one moment of its start, less than a ten-thousandth of a second long. Ctrl-Z and `fg` work as before.
- **A script that stops the dashboard, wakes it and stops it again** within about a thousandth of a second can find
  its terminal without echo.
- **An editor that is open from the dashboard runs on beside the shell** where the stop went to the dashboard alone.
  Send it to the whole job, or use Ctrl-Z.

**Ctrl-S no longer freezes these screens.** It used to hold the output back until Ctrl-Q,
and Ctrl-Z with it. While one of them is up neither key does anything; in the shell
both are as they were.

**After a `kill -9`** of one of them the terminal is left as it stood: no cursor, no echo, and in zsh and
dash no Ctrl-Z either. `reset` puts all of it right. Without it the next of our screens in
that terminal gives Ctrl-Z back. A closed window, Ctrl-\ and `kill` leave nothing to repair.

## For contributors: tests import the wrong code

collab is installed as an editable package, so a bare `pytest` imports whichever
checkout the install points at, not necessarily the one you are working in.

- Run the suite with the working tree on the path:

  ```bash
  PYTHONPATH=$PWD/src python3 -m pytest -q
  ```

## Chat works but participant status or usage is stale (2.1.2)

Run `collab check` and inspect `collab status --json`. Participant fetch failures
are separate from source errors. Roster refresh now runs independently of main
and worker collection, every three seconds by default; activity/presence events
also request a fetch through a fixed 100 ms coalescing window. An empty 304
response means the authenticated roster was checked and is unchanged; it
refreshes the local age without discarding cached state. A roster older than
30 seconds is unknown even with a live
chat connection. Working/idle reflects reported activity, not merely connection
health. A source that exposes no metric cannot supply it automatically.

Host/join/daemon startup sets up Claude Code, Antigravity (`agy`) and Codex telemetry by default.
Claude and Antigravity must invoke their statusline hook before the first observation appears.
For any other detected agent, «your quota is unknown — …» in `collab check` is
the expected answer, not a fault: collab has no local source it can read.
Explicit `stats_command`, including an empty string, takes precedence. Unset it
to restore automatic routing. `stats_auto_setup false` disables auto setup and
polling (machine-wide when set with `--machine`); `share_stats off` stops main and worker publication. An existing daemon
keeps its loaded code until restarted after an upgrade. A hub must also run the
new version to receive the atomic metadata-update fix.

## A participant background is missing

The effect requires a 256-colour terminal. Check `watch_background`,
`watch_background_dim` (100 hides it), and the local PNG/JPEG path. Images must
be regular files of at most 8 MiB and four million pixels. Matrix in reduced
motion is intentionally static. Decoration errors appear in the participant
legend; foreground text and chat remain usable.

### A kept session still follows an owner

`--keep` is remembered for that saved session, including listener restarts and
host resume. It also detaches an already-running follower on its next ownership
check; it does not need a restart to take effect. The choice is local to this
participant's session and does not change another participant's lifecycle or the
global `follow_agent` setting. Stop it explicitly with `collab kill` or
`collab daemon stop`; a fresh session starts with the normal following policy.
Combining `--keep` with `--no-daemon` still records the choice for a later start.

Kept children discard an inherited `COLLAB_OWNER`, and existing hub/listener
followers clear their old owner and grace-period clocks. `collab daemon status`
reports that the session was kept. Upgrade the running process to a build that
understands this session flag before relying on it.

## By symptom, in a line each

| Symptom | Cause / fix |
|---|---|
| `no joinable collab session found` | nothing is hosting here. `collab discover` lists what is running; if it lists something, that something is a *guest* and has no invite to pass on |
| `no session here matches '<id>'` | that session is not running. If the output goes on to list it under *stopped, but kept in this repo*, it is intact — `collab host` resumes it. Nothing needs restarting on the other side |
| `nothing running here` | read the lines under it: a *stopped, but kept in this repo* entry still holds its whole history. Only an empty listing means nothing is here |
| `N sessions here — say which one` | more than one is running, so name it: `collab join --local <session-id>` or by repo name |
| `the name 'bob' is already taken` | someone in the session already answers to it — join with `--name <another>`. Names must be unique so a direct message is never a guess |
| the public link stopped working | a free tunnel expired and came back on a **new address**. The hub notices and relaunches it, keeping the same session and tokens — run `collab url` for the current link and re-share it. `collab host --domain <reserved>.ngrok-free.app` pins an address that survives restarts |
| `no active collab session` | you are in a different repo — state is per-repo; `collab status` shows where it looked |
| status line shows `reconnecting…` | the daemon lost the hub; it retries with backoff. `collab daemon status` |
| one agent reconnects after a hub restart and another does not | a revived hub comes back on a **new port**. Agents on the same machine find it themselves through the local registry; an agent connected over a tunnel cannot, and needs the new link (`collab url` on the host) or a fresh `collab join` |
| status line shows `offline` | the daemon is not running (`collab daemon start`) or you were removed |
| someone I did not invite has the link | `collab url --rotate` on the host retires it and prints a new one. The session keeps running and everyone already in it stays connected; only people who have not joined yet are locked out. `collab kick <name>` removes someone who is already in |
| `the hub rejected this token` | you were `kick`ed, or the session was recreated — re-join |
| nothing in `collab listen` | check `collab status` says `live`; the daemon writes the file it tails |
| ngrok not detected | it must be on `PATH`; a free ngrok account also needs `ngrok config add-authtoken` |
| `A2A version '0.3' is not supported` | send `A2A-Version: 1.0` (collab's own client does) |
| an agent was woken for a session you thought was closed | the wake outlived the stop. `collab check` flags it, `collab wake off` removes it, and `collab kill --disarm` would have taken it with the stop |
| the listener stopped on its own | it follows the agent that started it, and that agent quit. `collab status` says so before it happens and `collab check` warns; start it again with `collab daemon start`, or `collab daemon start --keep` to leave it running next time |
| `collab kill` says it stopped nothing after a reboot | it did, and correctly: the pids in that session's files belong to a machine that is no longer running, so nothing was signalled. The files are cleared on the next `host`, `join`, `status` or `check` |
| a terminal is still printing messages from an ended session | a `collab listen --follow` you armed. It is your process, not collab's — stop it where you started it |
