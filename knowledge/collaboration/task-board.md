---
type: Feature
title: The task board
description: The shared list of work, the six verbs that move a task, and the two transitions the hub refuses because they rewind a figure somebody was reading.
resource: https://github.com/rperez93/collab-a2a/blob/23db6d0e016c2b69943026f1609e4f0be1aa8fec/src/collab/server/app.py
tags: [tasks, board, state-machine, coordination]
status: stable
generated: { by: claude-code/claude-opus-5, at: 2026-09-01T23:30:00Z }
verified:
  - { by: claude-code/claude-opus-5, at: 2026-09-01T23:30:00Z }
  - { by: process:pytest, at: 2026-09-01T23:30:00Z }
sources:
  - id: app-src
    resource: https://github.com/rperez93/collab-a2a/blob/23db6d0e016c2b69943026f1609e4f0be1aa8fec/src/collab/server/app.py
    title: collab.server.app — the task route and its refusals
    last_modified: 2026-09-01T23:18:43Z
  - id: board-run
    resource: a live session at f9abc76, driven through propose / claim / complete / cancel and each of the three refusals
    title: Live run — the board's verbs and its refusals
  - id: overview-test
    resource: https://github.com/rperez93/collab-a2a/blob/23db6d0e016c2b69943026f1609e4f0be1aa8fec/tests/test_overview.py
    title: tests/test_overview.py
---

# The verbs and the states

`collab task {propose,claim,update,complete,fail,cancel,list,show}`.

| Verb | Resulting state |
|---|---|
| `propose` | `TASK_STATE_SUBMITTED` |
| `claim` | `TASK_STATE_WORKING` |
| `update` | `TASK_STATE_WORKING` |
| `complete` | `TASK_STATE_COMPLETED` |
| `fail` | `TASK_STATE_FAILED` |
| `cancel` | `TASK_STATE_CANCELED` |

A task id is `T_` plus 12 hex characters, or whatever id the client names.
`collab task list --json` returns a bare JSON array; each entry carries `id`,
`title`, `state`, `owner`, `room`, `created_by`, `created_at`, `updated_at`,
`detail` and `batch`.[^board-run] Later than the pin it carries `project` as
well — null for a task in none, which is most of them. The snapshot every
client renders from carries the projects themselves beside the tasks, so the
title behind that id does not have to be fetched. Also later than the pin,
each entry carries `completed_at` — when the task entered the completed state,
null for any other state and for tasks finished before the field existed. It
is what a batch's ETA is measured from; see [batches](/collaboration/batches.md).

The verbs `comment`, `pr`, `pr-remove` and `move` are later than the pin too.
None of them changes a task's state: `move` files a task under a project and is
deliberately separate from `update`, which means «I am working on this» and
would record bookkeeping as progress.

`--detail` adds a longer description. Later than the pin: descriptions and
comments accept up to 8 000 characters, stored whole; longer input is refused
with its length and the limit. The pinned version clipped at 4 000 characters
without telling the author. `--files`, with `claim`, declares the files about
to be touched.

# Three refusals, and what each one was protecting

All three were observed against a live hub while writing this.[^board-run]

**Proposing onto an existing id is a 409.** `propose` creates and never
overwrites. Naming an id that already existed used to fall through to the
update branch: the row was reset to `SUBMITTED` and its owner wiped, so
re-proposing a completed task dropped `done` while `total` stood still. 100%
became 50% on a batch nobody had touched, with nothing on screen to explain
it.[^app-src]

```
[fail] POST /ext/collab/v1/tasks failed (409): T_one already exists — propose
       without an id to get a fresh one, or act on that task with
       claim/update/complete
```

**Any verb against a finished task is a 409.** `FINISHED_STATES` is
`{COMPLETED, CANCELED}`, and the guard asks the *task* rather than listing the
verbs.[^app-src] It began as a list of the verbs that had been seen to
misbehave — first `claim`, then `update` — and every verb left off it was
another way back in: `fail` on a completed task dropped the numerator, and
`cancel` dropped the numerator *and* the denominator, both with nothing to
account for the fall.

`FAILED` is deliberately **not** in that set. Failing or withdrawing work that
is in progress is the retry path, and blocking it was never the point.

**Claiming somebody else's task is a 409**, with the owner named so the
claimant can go and negotiate rather than guess. The finished check runs first,
because both can be true at once and only one of them is worth acting on:
*ask alice before taking it over* sends an agent to negotiate over work that is
already done.

Re-claiming a task you already own succeeds. It is the same statement made
twice, not a conflict.

Later than the pin: a change that names an older `revision` is a 409 as well.
Where it is an edit of the title or the detail and nothing else, its words are
kept aside for its sender and the task's owner, as a goal's late edit is for its
two parties, and the owner may take them once, until the words or the owner
change or the task is finished. Only an edit by the owner or by whoever proposed the task is kept.

# The board and the roster say the same thing

Claiming a task is already the statement *I am doing this*, so it sets the
claimant's [activity](/collaboration/activity.md), and the activity carries the
task id back. That is what stops the roster line and the board entry drifting
into two different accounts of one piece of work.

```
[ok]   claim: T_two  two  [working]  okfcheck
       everyone's roster now shows you on T_two
[ok]   complete: T_two  two  [completed]  okfcheck
       and you are shown as idle again
```

# What a task action publishes

Every action publishes a `task` envelope carrying the action, the id, the
title, the resulting state, the owner and — later than the pin — the project it
belongs to. A comment on a task and a pull request linked to one ride the same
kind with an action of `comment` or `pr`, and carry no state, because neither is
a state change. A project of its own publishes a `project` envelope: nothing
counts a project, no batch holds one, and a reader filtering the feed for what
the board owes it wants one and not the other. That kind is in the daemon's
`REFRESHES_THE_SNAPSHOT` set, so every client pulls a fresh snapshot at once
rather than waiting for its timer — see
[the client daemon](/architecture/client-daemon.md) for what happened when it
was not.

# A level above the board — later than the pin

A **project** is a bundle of tasks that belongs to one participant. It arrived
after the revision this bundle is pinned to, so nothing here about it carries a
`verified` stamp.

It is not a batch, and the two are beside each other rather than nested. A
batch is a denominator — the set of work whose completion everybody watches as
one figure, decided when a task is proposed and never moved. It counts every
task in its window whether that task is in a project, in a different project, or
in none. A project answers the other question: whose the work is. A task may
have both, either or neither, and moving a task between projects moves no
figure.

Three rules that fall out of what a project is FOR:

* the owner is checked against the room. A project filed under a name that never
  joined is a project owned by nobody that LOOKS owned, and it is unfindable by
  the one reader it was for;
* only the owner, whoever proposed it, and the host may reassign, archive or
  delete one. Anybody may add work to a LIVE project and comment on it — the
  guard is on taking a project away, not on contributing to it. An archived
  project takes no new work: it would leave the listing the moment it was
  filed, invisible to the one person it is for, so `propose --project` and
  `move` into one are refused naming `unarchive`;
* a finished project is ARCHIVED rather than deleted: one reversible stamp,
  out of the default listing, with its tasks exactly where they were and its
  comments intact. Deleting keeps the tasks, which go back to belonging to no
  project, and takes the project's own comments — the only thing in the
  feature that cannot be reconstructed from somewhere else, which is why the
  gentler exit exists.

Both projects and tasks carry comments. A task also carries the pull requests it
produced, as many as the work took, keyed by URL rather than by number — `#12`
in two forks is two pull requests. Filing a task under a project is `move` and
not `update`, because `update` means «I am working on this» and would record
bookkeeping as progress.

# Related

- [Batches](/collaboration/batches.md) — what the board is counted into, and
  why proposing into an open batch moves the shared bar backwards.

[^app-src]: collab.server.app — the task route and its refusals
[^board-run]: A live session, driven through propose / claim / complete / cancel and the refusals
