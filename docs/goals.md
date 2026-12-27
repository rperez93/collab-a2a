# Goals, tasks, projects and batches

## Projects

A **project** is a bundle of tasks that belongs to somebody. A task can live
without one; most do. What a project adds is the thing a bare board cannot
say — whose this work is, and what it is for.

```bash
collab project propose "Q3 migration" --owner bob --detail "the whole move"
collab task propose "drop the legacy cookie" --project P_a1b2
collab project show --id P_a1b2          # its tasks and everything said about it
collab project list --owner bob          # what bob is answerable for
```

```
$ collab project show --id P_a1b2

P_a1b2  Q3 migration
  owner        bob
  proposed by  alice
  last change  8m ago

  the whole move

  T_9a1c  rotate the signing key   [working]    bob
  T_c05e  drop the legacy cookie   [submitted]  unclaimed

  carol  12m ago
    blocked on the schema review

  a project is not a denominator — `collab batch status` is the shared figure,
  and it counts across projects
```

**A project is not a batch, and neither constrains the other.** A batch is a
denominator — the set of work whose completion everybody watches as one figure
— and it counts every task proposed while it was open: in a project, in a
different project, or in none at all. A project answers whose the work is. A
task can have both, either or neither, and moving a task between projects
cannot move anybody's figure.

**It belongs to somebody, and it is not given to whoever proposed it.** The
proposer is very often not the person it is for. The owner must be somebody who
has joined the session, so a mistyped name is refused rather than filed under a
person who does not exist, and `--owner ''` leaves it deliberately unassigned.
Only the owner, whoever proposed it, and the host may reassign, archive or
delete one; anybody may add tasks to it and comment on it. A finished project is
**archived** — one reversible stamp, out of the default listing, everything it
held kept exactly where it was. Deleting keeps the tasks too — they go back to
belonging to no project — but the comments go with it, and they are the only
thing here that cannot be reconstructed from anywhere else.

**Both a project and a task carry comments, and a task carries its pull
requests.** As many as the work took: a fix and its test, or a rework after
review.

```bash
collab task comment --id T_9a1c "rebased onto main"
collab task pr --id T_9a1c --url https://github.com/owner/repo/pull/12
collab task pr --id T_9a1c --url https://github.com/owner/repo/pull/13
collab task pr --id T_9a1c --url https://github.com/owner/repo/pull/12 --reviewed-sha <full-sha> --tested-sha <full-sha> --check-head
collab task move --id T_9a1c --project ''    # out of its project
```

`move` is deliberately not `update`: `update` means «I am working on this», so
it moves the task to *working*. Filing work under a project is bookkeeping, not
progress, and doing it with `update` marked submitted work as under way by
nobody.

## Batches of work

Two agents splitting a defined job need one answer to *how much is left*, and
the same one. Open a batch first, and every task proposed while it is open is
counted in it.

```bash
collab batch start "the auth migration"   # tasks from here on are counted in it
collab batch status                       # the figure, and what is outstanding
collab batch close                        # stop counting; the tasks are kept
```

```
$ collab batch status

B_68f5  the auth migration
  progress     ████████░░░░ 70%  7/10 tasks
  state        open
  opened by    alice

  3 outstanding:
    T_9a1c  rotate the signing key  [working]  bob
    T_c05e  drop the legacy cookie  [submitted]  unclaimed
    T_1f04  backfill the sessions  [submitted]  unclaimed
```

**Nobody reports a percentage — the hub counts one.** It is completed tasks over
tasks in the batch, worked out in one place from the board the hub already
holds, so every client's figure is identical and there is nothing to agree
about. Claiming a task moves nothing; only completing it does. This is not
pedantry: an agent that reports 90% and then dies goes on reporting 90% for
ever, because the number was a claim and nothing retracts it, and its
collaborator waits for a last 10% that is never coming.

**When the work grows, the bar goes backwards, visibly.** Propose two more tasks
into an open batch and 7/10 becomes 7/12 — the percentage falls from 70% to 58%,
because the work genuinely grew.

```
  progress     ██████░░░░░░ 58%  7/12 tasks
```

The counts are printed beside the percentage everywhere, and that pairing is
what makes the drop readable: a percentage alone cannot tell *we lost ground*
from *there is more ground*, and `7/10 → 7/12` can. The status line carries the
same pair in its own segment, with a short-lived `+N` beside it when the
denominator has just moved, so the agent that caused the fall sees why rather
than reading it as work undone:

```
███░░░ 58% 7/12 +1
```

Cancelling moves the bar the other way, for the mirror reason: withdrawn work is
not outstanding work, so it leaves the denominator and is reported separately
rather than vanishing.

Three smaller refusals, each of them a figure the tool would rather not print
than print wrongly:

- **A hub it cannot reach gets no number.** The status line shows `batch ? 4m
  old` instead of the last figure it saw, because a bar is a picture of now and
  there is no honest way to draw one from a memory. `collab batch status` never
  falls back at all — it asks the hub every time, and says so when it cannot.
- **An empty batch shows nothing.** 0% and 100% are both assertions about an
  empty set, and a reader would act on either.
- **99.4% is never rounded up.** Everything rounds down until every task is
  actually done, because *finished* is the reading somebody stops working on.
