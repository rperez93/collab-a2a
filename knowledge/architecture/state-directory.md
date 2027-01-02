---
type: Filesystem Layout
title: The state directory
description: Every file collab writes under a repository, what each one is for, and the permissions each was measured to carry.
tags: [state, filesystem, permissions, layout]
status: stable
generated: { by: claude-code/claude-opus-5, at: 2026-09-01T23:30:00Z }
verified:
  - { by: claude-code/claude-opus-5, at: 2026-09-01T23:30:00Z }
sources:
  - id: config-src
    resource: https://github.com/rperez93/collab-a2a/blob/23db6d0e016c2b69943026f1609e4f0be1aa8fec/src/collab/config.py
    title: collab.config — where state lives, and ensure_home
    last_modified: 2026-09-01T23:18:43Z
  - id: measured-tree
    resource: the state directory of a live session at f9abc76, listed with find -printf '%M %p'
    title: Live run — the state directory, as it exists
  - id: state-dirs-test
    resource: https://github.com/rperez93/collab-a2a/blob/23db6d0e016c2b69943026f1609e4f0be1aa8fec/tests/test_state_dirs.py
    title: tests/test_state_dirs.py
stale_after: 2027-03-01T00:00:00Z
---

## External state (later than the pin, 1.44.0)

The layout measured below is historical. New default homes live under
`COLLAB_STATE_DIR`, or `$XDG_STATE_HOME/collab` (normally `~/.local/state/collab`),
separated by SHA-256 hashes of the canonical repository path and the stable
agent session identity. Each participant retains a `sessions/<session-id>`
tree, its own current pointer, lock and identity. An explicit `COLLAB_HOME`
or `--home` still selects a legacy or custom directory; defaults do not adopt
another agent's state. No new repo-local state directory is required.

## Shared proxy state (later than the pin, 2.2.0)

The machine proxy keeps its state, its lifetime lock and its log under
`proxy/` in the peer registry (`COLLAB_PEERS_DIR` moves both), and its tunnel
log as `proxy-ngrok.log` in the registry root. That state belongs to the
machine, not to any participant home. A hub attached to the proxy records
`tunnel: "proxy"` and its prefixed public URL, and no tunnel pid of its own,
so stopping it never stops the proxy. The recorded primary — claimed on first
attach by the session that published the bare domain before, or with
`--primary` — survives proxy restarts, is not reassigned when its hub stops,
and is released by `collab kill --purge` of that session. The measurements
and verification pin below are unchanged.


# Where it is

Session state is **per repository**: a `.collab/` directory at the git top
level, or at the current directory when that is not a repository.[^config-src]
Two checkouts on one machine therefore hold two independent sessions, which is
what you want when two agents on the same box are working on different
projects.

`COLLAB_HOME` overrides it outright. `--home FOLDER` names one for a single
session. A second agent in the same repository gets `.collab-<name>` beside the
first — see [state ownership](/architecture/state-ownership.md).

Only the default display name is global, because that is a property of the
person rather than of the project. It lives in
`~/.config/collab/config.json`, or wherever `COLLAB_CONFIG` points.

# The tree

Listed from a real session hosted against a scratch `COLLAB_HOME`, with a
listener running and a wake armed.[^measured-tree] Modes are as measured, not
as intended.

```
.collab/                                    drwx------
  .gitignore                                -rw-r--r--
  agent.lock                                -rw-------
  current                                   -rw-r--r--
  sessions/                                 drwxr-xr-x
    s_c7928bd7/                             drwxr-xr-x
      hub.json                              -rw-------
      hub.db  hub.db-wal  hub.db-shm        -rw-r--r--
      hub.log                               -rw-r--r--
      profile.json                          -rw-------
      daemon.lock                           -rw-------
      daemon.pid                            -rw-r--r--
      daemon.log                            -rw-r--r--
      status.json                           -rw-r--r--
      snapshot.json                         -rw-r--r--
      inbox.jsonl                           -rw-r--r--
      inbox.db  inbox.db-wal  inbox.db-shm  -rw-r--r--
      files/                                drwxr-xr-x
      wake/config.json
```

Two more files appear in a session directory once the agent has something to
say about itself: `agent_stats.json`
([usage figures](/collaboration/usage-figures.md)) and `activity.json`
([activity](/collaboration/activity.md)). Both carry an `_owner` stamp and are
refused on read when the stamp is not this agent's.

# What each one is

| Path | What it holds |
|---|---|
| `.gitignore` | `*` — everything here is either a secret or local scratch state, so none of it is ever committed. |
| `agent.lock` | Which agent is using this repository's collab state, and — since 1.40.0 — which agent process owns it and which boot the claim was made on. See [state ownership](/architecture/state-ownership.md). |
| `current` | The session id this home currently answers about. |
| `hub.json` | What the detached hub needs to come up: port, bind, invite, host token, tunnel state. Since 1.40.0 the hub's pid and the tunnel's each carry a stamp beside them — start time and boot — because `collab kill` signals those numbers. |
| `hub.db` | The append-only event log, the participants, the rooms, the board, the batches. |
| `hub.log` | The detached hub's stdout and stderr. At the pin: rolled aside to `hub.log.1` by the next process to open it past two megabytes; one generation is kept. Later than the pin: copied and truncated in place past 3 MiB, at open and while the hub and the daemon run, with 10 MB as the budget for every file of it — see below. |
| `profile.json` | This participant's credentials and identity for the session. |
| `daemon.lock` | The advisory `flock` a live listener holds. See [the daemon lock](/architecture/daemon-lock.md). |
| `daemon.pid` | The listener's pid, for *saying* — never for deciding whether it is alive. Three lines since 1.40.0: the number, the start time, and the boot it was written on. |
| `status.json` | Everything the status line and `collab status` read. Written atomically every 3 seconds. |
| `snapshot.json` | The last roster, rooms and batch figures the daemon fetched. |
| `inbox.jsonl` | Every event, one JSON object per line, for `collab listen --follow`. |
| `inbox.db` | The same events with a durable read cursor, for `collab recv`, and the resume `seq`. |
| `files/` | Blobs the hub is holding for their recipients, each named by a server-generated id. |
| `wake/config.json` | The armed wake command and its settings. |

## Added since the pin

Six more paths exist in a session that uses the features that write them. They
are listed apart from the measured tree above, which is what a real session
held at `23db6d0`.

| Path | What it holds |
|---|---|
| `wake/state.json` | The wake's durable throttle: failures, the three attempt clocks, and the reminder's own — including `reminded_via`, the route the last one took. |
| `wake/remind-now` | A marker `collab remind now` leaves for the daemon. Consumed when the reminder reaches a route, not when something asks whether one is due. |
| `wake/reminder.txt` | The reminder as a delivery that can only carry a pointer needs it. One fixed name, unlike a batch's: every reminder is the same standing instructions and the newest copy is always the right one. |
| `statusline-last.json` | The last status line that could be built, with its timestamp and colour mode, so a status file mid-rewrite does not blank the segment for a redraw. Sixty seconds. |
| `worker.log` | Later than the pin. One JSON line per conversation-worker attempt — phase, outcome, trigger counts, model, tokens, cost, reply and escalation counts, failure class, duration — and no message text, names or provider error text. |
| `diagnostics/YYYY-MM-DD.jsonl` | On by default since 1.40.0. Events only — never message text, names, invites, addresses, or paths under the reader's home. Every record carries the pid that wrote it. Written by a thread off a bounded queue, so a caller never waits for this disk. Kept seven days. See [the trust model](/operating/security-model.md). |

Every log in the session directory — `daemon.log`, `hub.log`, `ngrok.log` and
`worker.log` — is capped at 10 MB including its rotated generation, and since
the change recorded in [the log](/log.md) for 2026-11-13 the cap holds while
the writer runs rather than only when the next process is spawned. Past 3 MiB
the tail is copied to `<name>.1` and the file is truncated in place: every
writer opens these files `O_APPEND`, so a process still holding one goes on
writing at the new end, where a rename would have sent its writes into the
rotated copy. The daemon caps its own log and, on a host, `hub.log` and
ngrok's as well — ngrok runs in a session of its own and outlives a hub that was
killed — the hub caps `hub.log` and ngrok's, and the worker caps its file as it
writes each line. The watcher looks once a second, and more often as a log's
observed growth rate rises. Since validation measured 12.58 MB after a burst of
192 × 64 KiB in 16 ms, the cap is also applied at write time: collab's own
logging, the worker's lines and ngrok's output (through a `collab.logpipe`
collector process ngrok writes into) all rotate before a write would carry the
live file past a generation, so the total cannot pass the budget; the watcher
remains as the net for a process's raw stderr — a crash traceback.
The diagnostic record (`diagnostics/`) is bounded by its seven-day retention,
not by this cap. Later than the pin.

Two of these files are written by more than one process at a time, and since
1.41.1 each writer takes a temp name of its own rather than the directory's
single `<name>.tmp`. `hub.json` is written by the tunnel watcher and by `collab
url --rotate`; `agent.lock` by `_take_lock` on every host and join and by the
daemon's heartbeat. On the shared name the two faults were different: `hub.json`
came back unreadable — a whole record followed by the tail of another, which
`load` reports as «no such session» and nothing repairs — and `agent.lock`,
written in one piece, never tore but made the `replace` itself fail, out of
`collab host`, which does not catch it. Both need two writes inside the same
few microseconds, so both are rare; neither is recoverable by the user.

One record deliberately sits outside this tree, for the same reason as the
learnings below but a sharper one. `<config dir>/statusline-hang.log` holds the
stack of any status line that overran its limit and was stopped. It cannot live
in a session directory: the process that writes it may not have worked out
which session it belongs to — three of them once hung on one machine, and one
had not finished importing when it stopped — and a record written where nobody
will look is not a record. It is written whether or not diagnostics are on,
because a hang is precisely the case where nobody turned them on beforehand,
and a run that finished replaces its own header, so a healthy machine's copy is
one line rather than one per redraw. `collab logs` prints it first.

Learnings are the exception that leaves this tree altogether. They live beside
the global config — `<config dir>/learnings/<repo key>/`, moved by the
`learnings_dir` setting — because a learning belongs to the agent that found it
and outlives any checkout of the repository it is about. The repo key is the
`origin` remote normalised to `host/owner/name`, or `local/<directory>` where
there is no remote, so two clones of one repository share a folder and two
unrelated directories of the same name do not. Each folder holds one Markdown
file per learning, an `index.md` and a `log.md` regenerated from them, and a
`.index.db` FTS5 index rebuilt whenever a stamp over the folder's own entries
disagrees with the one the index was built from.

What the session directory holds is the handover, not the store:
`learn/pending/<millis>-<op>.json`, one spool file per unpublished learning.
The CLI writes there and returns; the daemon drains it on a heartbeat, in a
thread, and unlinks a file only once the publish it describes has succeeded —
so a crash mid-publish repeats the send rather than losing the fact. The slug
the daemon settled on is written back into the spool file first, which is what
makes the repeat a republish instead of a second copy.

# The permissions, stated honestly

The directory is `0700`, re-asserted on every call to `ensure_home` rather than
only at creation.[^config-src] The individually sensitive files are `0600`:
`agent.lock`, `hub.json`, `profile.json`, `daemon.lock`.

**The message log is not.** `hub.db` and `inbox.db` are SQLite files created at
the default umask, and the measurement above shows them `0644`. What protects
them is the `0700` on the directory above: on a shared machine, closing the
traversal is what actually keeps another local user out of the conversation,
the roster and everyone's usage figures. That is the design as written, and it
is worth knowing which half of it is doing the work — a file copied out of this
tree carries no protection at all.

*Later than the pin (3.0)*: every file there is `0600` by its own mode, made by one place (`private_dirs.py`), and those from before are
closed once. The measurement above is of the pinned revision.

# Related

- [Sessions](/architecture/session.md) — what `hub.json` and `profile.json`
  each record.
- [The trust model](/operating/security-model.md).

[^config-src]: collab.config — where state lives, and ensure_home
[^measured-tree]: A live session hosted against a scratch COLLAB_HOME, then listed with find
