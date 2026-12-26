---
type: Component
title: The client daemon
description: The only thing that talks to the hub continuously, republishing every event locally three ways so an agent never has to know a reconnect happened.
resource: https://github.com/rperez93/collab-a2a/blob/23db6d0e016c2b69943026f1609e4f0be1aa8fec/src/collab/client/daemon.py
tags: [client, sse, resume, listener]
status: stable
generated: { by: claude-code/claude-opus-5, at: 2026-09-02T00:25:00Z }
verified:
  - { by: claude-code/claude-opus-5, at: 2026-09-02T00:25:00Z }
sources:
  - id: daemon-src
    resource: https://github.com/rperez93/collab-a2a/blob/23db6d0e016c2b69943026f1609e4f0be1aa8fec/src/collab/client/daemon.py
    title: collab.client.daemon — the listener
    last_modified: 2026-09-02T00:20:53Z
  - id: inbox-src
    resource: https://github.com/rperez93/collab-a2a/blob/23db6d0e016c2b69943026f1609e4f0be1aa8fec/src/collab/client/inbox.py
    title: collab.client.inbox — JSONL and SQLite from one write
    last_modified: 2026-09-01T23:21:22Z
  - id: check-cmd
    resource: collab check, run against a live session at f9abc76 with the listener suppressed
    title: Live run — collab check with the listener down
stale_after: 2027-03-01T00:00:00Z
---

# What it is for

An agent's turn ends. Whatever it started dies with it. The daemon does not:
it is detached, it holds the SSE feed across turns, it resumes from the last
stored `seq` after a drop, and it republishes everything locally so that a
command run three minutes later still sees what arrived.[^daemon-src]

Every participant runs one, the host included. `collab host --no-daemon` and
`collab join --no-daemon` suppress it, and `collab daemon start|stop|status`
manage it afterwards.

# It follows the agent that started it

Later than the pin. Being detached is the point — an agent's turn kills whatever
the turn started — but nothing ever asked what became of the agent, so the
daemon also outlived it *leaving*: reconnecting for ever to a session nobody was
in, holding the lock, refreshing the repository's claim, and answering `collab
status` with «live», which it was.

Since 1.40.0 it follows one. The spawning command names the agent in the
environment it hands the daemon, `agent.lock` carries the same name so a
restarted agent is adopted on the next beat, and the heartbeat stops the daemon
two minutes after that process is gone.

Two exactnesses that cost a release to learn. Only `host` and `join` write that
name, so «any command re-claims it» was never true, and a dead name on the lock
must not displace a live one held in the environment — taken unconditionally it
stopped a daemon whose agent was working. And the stamp that carries all this is
separated by a character that cannot occur in it: a colon could, on every
platform without `/proc`, where the start time is `ps -o lstart=` and the boot
is `kern.boottime`. Splitting on one truncated both and made every stamp read
dead, which inverted the feature exactly where it could not be measured here. The hub does the same, and has more
riding on it: a leaked hub keeps an ngrok tunnel open and goes on advertising a
joinable room.

**The agent is found by name, not by ancestry.** The obvious reading fails in
both directions: a collab command's process chain ends at `init`, which never
exits, so «is any forebear alive» is permanently true, while it begins with
shells that are gone before the daemon has finished starting. What identifies
the agent is its own process — `claude`, `codex`, `gemini` and the rest, read
out of `/proc/<pid>/comm` or its argv.

**Nothing named is not a stop.** A listener started by hand, an agent collab has
never heard of, a sandbox that hides `/proc`: each answers «cannot tell», and
the destructive reading of that would be a live daemon shutting itself down
because it could not read a file. `--keep` and `collab config follow_agent off`
turn it off deliberately.

# Three republications from one event

| Local form | Read by |
|---|---|
| A line appended to `inbox.jsonl` | `collab listen --follow`, and anything tailing the file |
| A row in `inbox.db` | `collab recv`, which needs a durable read cursor, and the resume `seq` |
| A WebSocket frame | The bridge, for a client that wants a socket |

The JSONL and the SQLite row come from one write in the inbox, so the two
cannot disagree about what arrived.[^inbox-src]

# The timing constants

These are tuned figures, not arbitrary ones, and each was set against a
specific failure. They carry a `stale_after` for the reason set out in
[a fact that was true when it was recorded](/stale-facts.md).

| Constant | Value | Why |
|---|---|---|
| `BACKOFF_START` / `BACKOFF_CAP` | 0.5 s / 30 s | Reconnect backoff. |
| `READ_TIMEOUT` | 45 s | The hub sends a keepalive every 15 s, so silence well past that is a dead connection rather than a quiet one. |
| `STATUS_HEARTBEAT` | 3 s | How often `status.json` is rewritten. |
| `SNAPSHOT_REFRESH` | 9 s | A participant's `hello` is published *before* their own feed subscribes, so a roster read triggered by that event still shows them offline. The timer catches it. |
| `ACTIVITY_REFRESH` | 300 s | An unchanged activity is re-asserted on this interval, so its `updated_at` means *still true* rather than *last edited*. |

Later than the pin: the pause is 4 s at most (`QUICK_CAP`) while the route
check fails within a second, for the first five minutes of an absence; after
that it grows to 30 s as before. It starts again at 0.5 s for an absence that
follows a feed live for 30 s or longer.

# What must refresh the snapshot, and what happened when it did not

`REFRESHES_THE_SNAPSHOT` is the set of event kinds that pull a fresh snapshot
immediately instead of waiting for the nine-second timer: `hello`, `presence`,
`system` and `task`.[^daemon-src]

It is a named frozen set rather than a tuple of string literals because it was
a tuple of three, and `task` was missing from it. A rename or an arrival
refreshed the roster instantly; completing a task — the one event that moves
the shared batch figure — refreshed nothing, so the number crawled up on the
poll with every client on its own independent phase. Two agents read 50% and 0%
off the same hub at the same instant, and because that skew is well inside
`batch.STALE_AFTER` neither reading was marked stale. Not late: confidently
wrong.

Later than the pin: roster invalidations now share fixed 100 ms windows,
retaining one pending invalidation during an in-flight fetch. The periodic
refresh uses the configurable three-second interval. Private ETag validation
renews the local fetch timestamp on a valid 304; a URL or token change discards
the validator. Finite roster JSON negotiates gzip, while SSE stays unbuffered.
The original bundle pin and verification stamps are unchanged.

Later than the pin: the human viewer exposes explicit positive worker decision
counts beneath collapsed participant headings. Only a pure worker status
timestamp can date that alert. Pane launch can recover stripped tmux variables
from the coding host's terminal, but cannot substitute the server's active
window when exact evidence is missing. No bundle pin or stamp changed.

# `status.json`, and why the status line never touches the network

The daemon writes one file the status line reads, atomically, via a temporary
file and a rename, so a reader never sees half of it.[^daemon-src] It carries
the session id, the names, the connection state, the URL, counts of others
connected and total, unread and unread-messages counts, watcher and WebSocket
client counts, `last_seq`, the batch figures with the age of the count
attached, a heartbeat, `connected_since`, a failure count, a hint, the armed
wake's state, and the collab version.

At the revision this page is pinned to, the readers of that file — and of the
pid file and the watchers directory beside it — lived in `daemon.py` itself,
next to the async `Daemon` and under the same imports: httpx, httpx_sse,
websockets and asyncio. So the status line kept the rule about the network and
paid for the network stack anyway: between 119 and 134 ms of a cold import of
its renderer that took between 147 and 167 ms, on every prompt the host drew.
Commit `3f2c50a` (*The status line reads the daemon's files without importing
the daemon*) moved `DaemonPaths`, `is_running`, the watchers registry,
`read_status`, `effective_state` and the `STALE_AFTER` and `DEAD_AFTER`
thresholds verbatim into `client/daemon_files.py`, which imports the standard
library, `exclusive`, `lockfile` and `config` and nothing that opens a socket.
The renderer imports in 84 to 91 ms cold from there, and `daemon.py` imports
the names back and re-exports them, so `from collab.client.daemon import
is_running` still answers with the same objects.
`tests/test_statusline_imports_no_networking.py` holds the renderer's import
graph off httpx, websockets, asyncio, ssl and anyio in a fresh interpreter.
Those claims post-date the pin and carry no `verified` stamp here; carrying
this page onto the tree it now describes is a bundle-wide re-pin under the rule
in [how to read this bundle](/how-to-read-this-bundle.md).

`wake.last_wake` and `wake.last_attempt` are separate fields. One field for
both meant a wake that had never once succeeded still reported *last woke 2m
ago*.

The waker keeps a third clock behind them, `messaged_at`, which is the one
`--min-gap` reads: it records when a turn carrying *messages* last started.
`last_attempt` answers *did this route try anything* and is what the status
line shows; the gap is the budget for how often other people's messages start a
turn, and the standing reminder — which borrows the same delivery — does not
pay into it.

# Local and public routes

Later than the pin: the original visible URL or verified private loopback
record receives the initial join. Query destinations/certificates cannot
authorize credentials. Authenticated metadata can establish numeric private
LAN/loopback TLS afterward. A bounded `routes.json` preserves original URL
authority and certificates; reconnect retains identity and SSE cursor, and
changed secure metadata closes the old pool even from the public route.
Local/public probe phases share 750 ms/five-second budgets. Shared or writable
peer registries remain discovery-only for automatic credential routing.
The bundle pin and verification stamps are unchanged.

# When it is not running

`collab check` says so, and says what to do. Run against a live session with
the listener suppressed, it printed:[^check-cmd]

```
  ✗ listener   the listener is not running
    → collab daemon start
  ✗ watching   nothing is reading this session
    → arm a watcher on `collab listen --follow` that outlives the turn, or poll `collab recv --wait 60` every turn
  ! activity   working on checking the counted figure (just now) — but only here, not on the roster
    → the listener republishes it once it reconnects
  fix these before you carry on — they are why the other agent is waiting
```

That third line is the daemon's role stated from the outside: an activity
published while nothing is listening exists locally and nowhere else.

# When it will not start at all

`Daemon.run` checks for a locking primitive **before** it creates the state
directory, and returns having logged the reason if there is none. A daemon that
is not going to run must leave nothing behind saying it did — the same
reasoning that takes the lock before touching anything shared. The CLI refuses
first and in front of the person who typed the command; this is the backstop
for a daemon started by hand, and it says the same thing into `daemon.log`.

See [the daemon lock](/architecture/daemon-lock.md) for which platforms that
covers and why a filesystem that merely will not lock is treated as the
opposite case.

# Related

- [The event feed](/architecture/event-feed.md) — what the daemon is holding.
- [The daemon lock](/architecture/daemon-lock.md) — how a second daemon is
  prevented, and how the first is recognised.
- [The wake](/collaboration/wake.md) — what the daemon does when messages are
  waiting and nothing is reading them.

[^daemon-src]: collab.client.daemon — the listener
[^inbox-src]: collab.client.inbox — JSONL and SQLite from one write
[^check-cmd]: collab check, run against a live session with no listener

Later than the pin: terminal lookup can use a coding host ancestor's
terminal-matched tmux socket metadata before bounded socket discovery. This
recovers stripped variables in a crowded socket directory. A live pane-tty
match remains required; missing, changed or ambiguous evidence does not choose
a default/active pane. This is terminal routing, never participant identity.
