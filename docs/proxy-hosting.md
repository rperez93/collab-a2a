# One tunnel for multiple sessions

`collab host` can attach a session to a shared machine proxy, one tunnel for
every session on the machine. The public link is
`https://domain/s/<session_id>#<invite>`. The proxy preserves authentication,
streams events and file bodies, and routes only to local live host records.

It is the default from 2.2.0 (`proxy` defaults to `auto`): after upgrading,
`collab host` attaches to the machine's proxy and a session's address becomes
`/s/<session_id>`, except for a session that served the bare domain with its own tunnel
before, which keeps it, so links handed out then (the root, with the invite
in the fragment) still reach it. A session born on the proxy never takes the
root automatically. `collab config proxy off` or `collab host --tunnel
own` keeps a hub on its own tunnel.

```bash
collab config proxy on                 # every session on this machine
collab host --tunnel proxy             # this session only
collab host --tunnel own               # this session on its own tunnel
collab host --no-tunnel                # local only
```

`on` and `auto` use the shared proxy; `off` uses a separate tunnel per hub.
`proxy` is a machine setting: one proxy serves the whole machine, so an
agent's own settings layer cannot choose it.

## The primary session

A bare-domain link (no `/s/<id>`) reaches one session, the **primary**: every
link handed out before the proxy existed is such a link, and it named the
session that held the domain then. That session claims the primary itself on
its first attach — it published the root before, so its old links must keep
reaching it — and any session can ask explicitly with `collab host --primary`
(which implies `--tunnel proxy`). The choice is kept with the session, so a hub
its daemon revives asks again. Starting or restarting the proxy never chooses
one, and a session born on the proxy never claims it by itself. Once recorded, only that session may set it; a second
session asking is refused, `collab host` says which session holds it, and the
refused claim is not kept (ask again with `--primary` once the slot is free). The
primary remains fixed when that session stops: the bare route returns 404,
never another session, until it is hosted again. `collab kill --purge` of the
primary session releases it, since a purged session never comes back.
Otherwise, changing it is deliberate: with the proxy stopped, remove `primary`
from `proxy/state.json` in the peer registry.

Only a session whose hub attached itself to the proxy (`--tunnel proxy`) is
routed at `/s/<id>`; one with its own ngrok, a failed tunnel, or a record from an
older collab is not. Guests of a session that is NOT the primary must rejoin
with its `/s/<id>` link once it moves behind the proxy: their old bare-domain
link reaches the primary's hub, which refuses their token (the daemon then
says it was removed — it was not; it needs the new link).

A session its host kept local (`--no-tunnel`, or `COLLAB_NO_TUNNEL=1`) is
never routed: the proxy reads each session's own record on this machine and
skips it, so it is a 404 at `/s/<id>` and on the bare domain, and stays one
when its daemon revives its hub. A session whose record the proxy cannot read
is not routed either.

An explicit host mode is saved for resume. Local-only hosting starts neither
kind of tunnel. A requested domain differing from a running proxy produces a
visible error; choose a separate tunnel if that different domain is intended.

The hub never owns the shared proxy PID or its tunnel PID. Stopping a hub
withdraws only its route; other sessions keep serving. The proxy exits after
60 seconds without live host records. If it dies, a hub watcher restarts it
on its next tunnel check. Local clients remain able to use their direct hub URL.
A hub that starts and finds the proxy of an older collab ends it and starts its
own, if no other live session is behind it. If one is, it stays and `collab host`
says so: `collab kill` every session you host on this machine, then `collab
resume` each. One whose record does not prove which process it names is left
alone too, and `collab host` says which. The proxy belongs to your user account,
like the registry.

## Moving a session onto the proxy

A session on its own tunnel holds its reserved domain, which on a free ngrok
account is the one endpoint. Moving it is one command:

```bash
collab host --resume <session_id> --tunnel proxy --primary --keep
```

It does the cutover in order. It records the new mode with the session, so a
hub revived meanwhile comes up attached. It stops the session's listener first
and waits for it, since the listener is what revives a dead hub. It then stops
the session's running hub, whatever its tunnel, and its own ngrok, by their
recorded stamps, and waits — up to 20 s each — until they have exited. Only if
the session's record still names the hub it stopped does it start the new hub,
whose proxy takes the same domain. If anything has not exited, or a hub was
started for the session meanwhile, it stops and says so rather than starting a
proxy ngrok would refuse (ERR_NGROK_334) or a second hub. Like any `host --resume`
it mints a new invite; guests already in the session keep their tokens, and the
bare-domain address they hold reaches the primary. The proxy never seizes or
kills a tunnel some other session holds: a domain in use there produces the
provider error and leaves the hub available locally.
A reserved domain preserves remote URLs across restarts; an unreserved address
may change and must be re-shared. Use `collab url` to inspect the current link.

Proxy state and process logs live in `proxy/` under the machine peer registry;
the tunnel log is `proxy-ngrok.log` in the registry root. `proxy/proxy.log` is
capped like `hub.log`, at 10 MB with its rotation, while the proxy runs. Startup
errors are also stored in the host session for its normal tunnel diagnostic.
The proxy owns its tunnel supervision; a hub merely observes the shared address.

## What a second copy of a session would cost

No write waits for a second copy: a standby's copy follows behind (see «A
standby's copy» in [state-storage.md](state-storage.md)), and a host that is
lost takes the session with it until it returns. Before a design was chosen, the cost of keeping a second copy was measured on the hub's real write – one
commit to its database – with a copy in a separate process and a delay added
to the link (`benchmarks/replica_latency.py`; one writer, a constant delay, no
batching, so these are the figures of a single waiting write).

| What the write waits for | 0 ms link | 20 ms | 80 ms | 200 ms |
|---|---|---|---|---|
| nothing – no copy | 2.2 ms | – | – | – |
| nothing – a copy is sent to, not waited for | 2.9 ms | 2.6 ms | 2.8 ms | 4.7 ms |
| the one copy has committed | 5.9 ms | 26.8 ms | 97.5 ms | 217 ms |
| the first of two copies (a majority of three) | 5.1 ms | 26.1 ms | 96.4 ms | 216 ms |
| the same, the other copy ten times further | 5.0 ms | 26.3 ms | 96.1 ms | 220 ms |
| both copies | 6.2 ms | 26.2 ms | 100 ms | 220 ms |

Median of 200 writes per cell up to 20 ms, 50 at 80 ms and 20 at 200 ms; the
95th percentile is within 15 % of the median in every waiting cell but one
(143 ms for one copy at 80 ms). Measured on one Linux machine while three
other test runs were using it (load average 30), so the commit itself is
slower here than on an idle disk; the hub's own CPU stays under 1.2 ms a write
in every mode.

Three things follow, and the design must be read against them:

- **A write that waits for a copy costs one round trip plus two commits** – its
  own and the copy's: 5 to 20 ms above the link's delay in the table. Over a
  tunnel of 80 ms that is about ten writes a second from one writer, against
  447 with no copy.
- **A copy that is not waited for costs 0.4 to 0.7 ms at up to 80 ms of delay
  (2.5 ms at 200), and protects only what has arrived.** At the instant the last write returned, 12 to 28 rows had
  not been acknowledged. That count is a reading taken at one moment; it is not
  a bound on what a failure would lose.
- **Waiting for a majority hides a slow copy from the writer and not from the
  record.** With one copy ten times further away the write took no longer, and
  that copy was 8 or 9 rows behind when the run ended – up to 1.8 s to catch up
  at 200 ms.

The other half of the same question – what it costs the host to ask its own
public address which session answers – is 5 to 19 ms when the address is
healthy, the five-second deadline when it is silent, and about 0.4 s of CPU an
hour at the default interval.

## Surviving a lost host: what was chosen, and what stays off

Four ways for a session to outlive its host were put to the same test before
any was built (`benchmarks/recovery_model.py`): a model of each one's rules,
run over 5,000 seeded schedules of 60 events – splits of any shape, a timeout
that fires whatever the host is doing, a crash at each point of a write, a
handoff whose four steps are four separate events with anything able to fall
between them, a restart with stale state, a competing candidate, restoration.
Three properties were checked on every schedule. A cell is the number of
schedules that broke it.

| Design | One history | Nothing acknowledged is lost | No action runs twice |
|---|---|---|---|
| A standby promotes itself on a timeout; the larger term wins | 2,803 | 3,110 | 333 |
| One asynchronous copy, promoted by an operator | 888 | 1,104 | 87 |
| Planned handoff only – freeze, catch up, relinquish, one grant | 0 | 0 | 0 |
| Three voting copies, majority commit, votes kept on disk | 0 | 0 | 0 |
| *control: the same with one voting rule removed* | 527 | 523 | 27 |
| *control: planned handoff without its freeze* | 75 | 185 | 20 |

The two controls are there to show the test can see a fault: each is a design
that holds with one of its rules taken out, and each fails. Every row is with
the claim described below; without it the two designs that hold still ran an
action twice in 143 and 159 schedules.

**Chosen: planned handoff.** A host hands a session to an enrolled standby
while both are reachable, and in no other way. If the host is lost, the
session pauses until it returns or its owner restores it; nothing is promoted
because a clock ran out. In the model no schedule ended with a session nobody
could write to once every machine was back.

**If the grant is lost.** Relinquished, grant not received: if its disk is lost
the session cannot continue. The old host gives the session away in one write
that also holds the only grant, and hands that grant to the standby in the same
answer. If the answer never arrives, nobody can write until the old host is back
and hands the same grant over again. If its disk is gone by then, only the copy
is left, and no command starts a session from it. The host's human
reads this before approving a handoff. How to hand a session over is in
[state-storage.md](state-storage.md); how a member comes back after one is in
[compatibility.md](compatibility.md).

**Automatic promotion is not built.** No machine takes a session over by itself
when its host is lost. Two parts of it exist and are held by tests; nothing in
collab uses either.

- **The rules by which three machines choose who writes** (`server/quorum.py`):
  a majority of votes, each on disk before it is told. A machine that keeps
  standing for election ends no healthy host's term: it asks first whether it
  could win, and whoever hears a leader says no. A machine that starts again may
  have an older copy of its votes, put back from a backup, and cannot tell; it
  counts for nothing until it has heard both others, and then votes for no record
  that goes less far than theirs. The price is pauses; a machine that waits says for what. With one machine
  lost, a second that only starts again stops the session until the lost one is
  back or a person says that nothing was put back. If the lost one alone had the
  last entry and the second heard of it, only the lost one ends it. **Safe only
  while one machine at a time has been put back from an older copy, and the next
  only after the first has the whole record again.** With two, a stored write can
  be lost and nothing notices. Even with one machine put back, the session can wait
  for good for an entry that no machine has any more, also one that was never stored.
  Nothing here ends that yet; the machines say that this is what they wait for.
- **The way from a session's file to a record that such a majority has on disk
  before a write is one** (`server/ordered.py`). It costs more than a round trip:
  with all three voters on one disk and no line between them a message took
  8.6 ms against 0.64, and on a slow disk 179 against 25 (medians of 200, on a
  machine at rest). The signs of life of the three cost about a third of a percent
  of a core together.

*What was shown, in what.* With a store in each of three processes of one computer,
on drawn schedules: one history, nothing acknowledged lost and no operation twice,
while processes were killed, frozen, cut off, and put back from older copies one at
a time. With three stores in one process: competing candidates, a line cut one way,
a clock days wrong. On the votes alone, without a store: a record whose end was torn
off. The drill below ran on three isolated hosts, containers on one computer with
their files in memory: five runs to the end, one history each time, and nothing lost
of some 800 writes that had been called stored. A new leader was there in 5 seconds
after a crash, and in 11 to 55 where a machine had fallen silent. Three more runs
stopped before their end on what the drill itself expected, which its first lines
name; none on a lost write or a second history. *Not shown:* three
computers, their disks, a real line, a power cut; a loss during a transfer, a route
that expires, a voter that is revoked; and anything that a hub would answer.

*What it still takes:* a network between the voters; the hub writing through the
record, and hearing from a majority before a read that decides who may see
something, since a machine that is cut off goes on answering reads; and a way for members to believe a new host that the lost one never signed
for. Three more things are needed once it is used: replacing a machine that is
lost for good, shortening the record, and taking a new version of the tables. `benchmarks/three_voters.py` is a drill on throwaway
sessions for whoever has three machines. We have run it on one computer.

**What a member sees when it has no connection.** After a minute its
dashboard (HEALTH) says «no connection to the session from here since 10:31»,
how far it has the session, and that nobody takes it over by itself. It is what
that one listener knows, and not that the host is lost: a tunnel may be down, or its
own network. Where something does answer in the host's place that it cannot use –
another session's hub, a refusal, a host that has handed the session on, an answer
it cannot read – it says that instead, with what to do; of several addresses only
if each of them answered. A standby's address says on
`/health` that it has none now, without a time and still with `503`. Nothing of
this is said, or changes, while the session answers, whatever becomes of a
standby. The asynchronous copy serves the planned handoff and nothing else. No command starts a session from it after a host is lost.

**How a write without authority is stopped.** The hub writes from more than
forty places in ten modules; a check at each would be forgotten at the next.
So the rule is held by the database (see «Which host may write a session» in
[state-storage.md](state-storage.md)).

- One row in the session's own file says which term this file belongs to and
  whether it is `active`, `frozen` or `relinquished`, with the one grant a
  relinquished host has issued. It lives in the same file as the data, so a
  restored copy carries its own fence.
- A trigger on every shared table refuses any insert, update or delete unless
  that row says `active`. It covers the routes, the background jobs – the
  timeline, retention, the reaper – and whatever is written later; a test
  must list the tables from the database itself so a new one cannot arrive
  unfenced. Measured: 0.6 to 1.1 µs a row, against a commit of about 2 ms.
- A hub reads that row when it starts, before it opens a port or a tunnel, whoever started it. If the session is already served elsewhere, it ends there and the machine becomes a member. A relinquished host whose successor has not been heard from does start, tunnel included: it takes no writes, answers reads, hands its grant to the one machine named in it, and ends once that machine serves.
- Every client asks an address which session answers, and under which term, before a token leaves. It keeps the highest term a host has proved, with that host's signing key. It sends nothing to a host that names a lower term, or a higher one without a chain of signed grants from the host it knows. Term 1 is served without proof, as older hubs give none. It sends nothing to an address that names no session, and it goes to an address of its own machine directly, whatever proxy the environment names.

**How an action is stopped from running twice.** An action outside the hub –
starting an agent, typing a goal or a wake line, carrying out an approved
request – is recorded as *about to run* before it runs, by
the machine that runs it; the station's launch journal does this today. One
that is claimed and not recorded done is never run again by anybody: it is
«uncertain», and its receiver or a person settles it. On a change of host,
approvals and permits not yet used are void, used ones stay used, everything the old host accepted moves with the session. What a member had not sent yet goes to the new host as usual, where an edit to a goal that has moved on is kept aside as a proposal.

What the model leaves out: it exchanges whole messages between machines that
can reach each other, so a crash falls between steps and never inside one;
it has no disk that lies about a write; and it is the rules, not the code.
