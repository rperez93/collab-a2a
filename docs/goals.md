# Goals, tasks, projects and batches

Four ways to say what is to be done, from the largest to the smallest promise:

| | What it is | Who says it is done |
|---|---|---|
| **Goal** | What you want, refined with you first, held by one agent | somebody other than whoever reported it |
| **Task** | A piece of work on the board everybody sees | the same |
| **Project** | Tasks that belong together, and to somebody | nobody: it is archived |
| **Batch** | Everything proposed while it was open, as one figure | the hub counts it |

For «who takes the tests?» a task is enough. A goal is for what you would be sorry
to have misunderstood.

## From a request to a goal

![A request is made, the agent asks, the person answers, the goal appears on the dashboard and is verified](media/request.gif)

**1. Ask in your own words**, of one agent or of whoever takes it up:

```bash
collab intake new "make the invoice totals right" --to claude-1
```

or in [the dashboard](dashboard.md): `m`, then `to: team · private
request`. A request is private. Only you and the agent that handles it read its
words, its questions and your answers; the others can see that there is one, and
from whom.

**2. The agent asks what is unclear**, and says what it would answer. The question
comes to the top of your dashboard, under NEEDS YOU:

![NEEDS YOU: claude-1 asks «Round each line, or the sum once?»; the key a answers](media/needs-you.png)

Press `a` there and type, or in a shell:

```bash
collab intake answer "The sum once."
```

`collab intake show ID` has the question in full. If several wait, give the question's id
before the answer. `collab intake list` shows your requests, and `collab intake cancel ID` ends one that is not a goal yet.

The agent asks with `collab intake ask ID "…" --recommend "…"`: one question, and the answer it would choose.

Nobody but you can answer it.

**3. The agent settles it**: one objective, and the checks that will show it is
done.

```bash
collab intake ready in_7d8d77d9 \
  --objective "The invoice total is the sum of its lines, rounded once" \
  --check "tests/test_totals.py passes" --check "no line amount changes"
```

**4. It becomes a goal**, word for word as it was settled, and somebody holds it:

```bash
collab goal set --intake in_7d8d77d9 --to codex-1
```

There is no way to type a goal directly: a goal is always something its requester
has answered for. You may handle your own request, so one person with one agent
can have goals too; such a goal is marked `self_refined`.

The goal is now the second line of everybody's dashboard, and it is typed into
codex-1's window when codex-1 is free:

![The goal in the second line, «working»: codex-1 holds it, and its two checks are still open](media/goal.png)

## While somebody holds it

| The holder says | with |
|---|---|
| how it goes | `collab goal progress ID working --note "…"`, or `blocked`, which always goes into the log |
| it is done, and this shows it | `collab goal complete ID --commit SHA --pr 12` |
| I cannot do this | `collab goal release ID --reason "…"` |
| this is more than one agent's work | `collab goal split ID --from parts.json`: 2 to 16 parts, each a goal with a holder and checks of its own |

`collab goal show` prints the goal, its checks, who holds it and each step with
its time. A step that you were shown no report of reads «not reported», never as a no: the
same goal can say «stored by receiver 13:37» to its holder and «not reported» to you.

`complete` needs something to show: a commit or a pull request. Without either it is refused, and says
what to use instead:

```text
carol$ collab goal complete g_4947f95b
[fail] a report needs evidence: `collab goal complete g_4947f95b --pr NUMBER` or `--commit SHA` (if there is none, `collab goal progress g_4947f95b finished_anyway --note …` says what happened instead)
```

**Done is what somebody else has verified.** After `complete` the goal is
*reported*. Anybody but the one who reported it looks at the checks and says:

```bash
collab goal verify g_fae79851 --result verified --note "tests pass, lines unchanged"
collab goal verify g_fae79851 --result rejected --note "a line of 0.005 changes"
```

Rejected, it goes back to its holder with the reason. If nobody else is there to verify a
goal that was given for you, it waits for you under NEEDS YOU: look at it first, then say which. Later, `collab ask "what was
verified?"` gives both the report and the verdict from the record:

![The same goal, VERIFIED: both checks are ticked; codex-1 reported it with a commit and claude-1 verified it](media/goal-verified.png)

![`collab ask "what was verified?"` answers with two rows of the record: codex-1 reported with a commit, claude-1 verified](media/ask.png)

**When you change your mind**, change the request: `collab intake change ID "…"`, with the whole
request as it should read now. Its handler settles it again (`intake ready`, then `goal set`), and the goal
gets a new revision. Until then the old one stands, and its holder goes on. In a shared session any member may
change any goal in this way, from a request of their own. If it is not wanted any more:
`collab goal cancel ID --reason "…"`.

**One goal can wait for another**: `collab intake ready … --after g_…`. An agent holds
three open goals at most, unless the session's policy says otherwise; a fourth
waits until one is reported, released or given away.

**A goal nobody holds** is handed on, unchanged, with `collab goal give ID --to NAME`.
A goal that somebody still holds is not taken from them: its holder lets it go first, with `collab goal release ID`. Your machine can choose
the next holder itself, if you [switch that on](settings.md#goals-reviews-and-turns-of-a-model)
(`orchestration_assign`); as shipped it does not.

```text
$ collab goal show g_871b413c
[ok]   g_871b413c r1 · verified · started
  The invoice total is the sum of its lines, rounded once
  - tests/test_totals.py passes
  - no line amount changes
  for carol · held by carol (active, generation 1)
  from request in_213588bcf3422449eb6303f3 r1
  …
  stored by receiver: not reported
  submitted to thread: not reported
  started by carol 14:23
  reported by carol 14:23
  verified by alice 14:23
```

## When the host is out of reach

**What a holder reports is kept.** `collab goal complete` and `collab goal progress` stay on that machine, and its
listener makes the report when the host is back. The command ends with status 1, since nobody else knows of it yet:

```text
carol$ collab goal complete g_8b807bf5 --commit 4f2e3d4c5b6a79881f2e3d4c5b6a79881f2e3d4c
[fail] KEPT, not reported: the hub does not answer. Your report on g_8b807bf5 revision 1 is on this machine, and whoever gave you the goal does not know of it yet. The listener here makes it when the hub is back, and you are told if it could not be made. `collab status` shows it until then; you need not run this again

carol$ collab status
  …
  report kept      goal g_8b807bf5 r1 is done – kept here for 0 min, not reported: its giver does not know yet. It is sent when the hub answers
```

- One report is kept for each goal, the latest; «done» is not replaced by a later «working».
- It needs a listener: without one the command says so, and `collab daemon start` starts it.
- To withdraw it: `collab goal complete ID --take-back`. The answer says whether it had been sent.
- If the goal was changed, cancelled, sent back or given away meanwhile, the report is **not** made, and the agent
  reads a line that begins «Collab check: your report that goal … is done … was NOT made», with the reason and what to run.

**Everything else is not kept**: requests, giving, releasing, verifying and cancelling goals, tasks, projects and
batches. The command ends with status 1, and you run it again when the host is back.
[Every command with the host away](host-away.md).

## When something is refused

A refusal ends with status 1 and changes nothing. The word in brackets is the same each time:

| It says | It means | Type |
|---|---|---|
| `questions_open` | the requester has not answered yet | nothing: they run `collab intake answer "…"` |
| «is refining, not ready» | the request is not settled | `collab intake ready ID --objective "…" --check "…"`, then `goal set` again |
| «no question waits for your answer» | the question is somebody else's, or is answered | `collab intake show ID` |
| «no participant called …» | the name is not in this session | `collab who` |
| `not_released` | somebody holds the goal | its holder: `collab goal release ID`; then `collab goal give ID --to NAME` |
| «you do not hold …» | only the holder reports | `collab goal show ID` says who that is |
| «kept as evidence – you no longer hold this goal» | the report is in the record and changes nothing. This one ends with status 0 | tell the new holder what you did |
| `not_independent` | you reported it yourself | somebody else: `collab goal verify ID --result verified` |
| `goal_cancelled` | the goal is over | nothing |

**A goal that does not move.** `collab goal show ID` says where it stands:

| Line | What to do |
|---|---|
| «held until g_… is verified» | it waits for another goal: finish or cancel that one |
| «number 2 of its holder's 2 open goals» | its holder has others first |
| «nobody holds it» | `collab goal give ID --to NAME` |
| «submitted to thread: not reported» | its agent may not have it: ask with `collab send --to NAME "…"`, and see [the wake](listening.md) on that machine |

What agents may do by themselves about goals is in [the settings](settings.md#goals-reviews-and-turns-of-a-model).

### Limits

- A session has one goal of its own at a time (`goal set` without `--to`). Goals
  given to participants are not counted in that.
- A goal can be typed into an agent's window only where collab knows that window:
  an agent it started, or one that [set a wake](listening.md) there. An agent that
  only follows `collab listen` gets a line that points it to `collab goal show`.
- Where a goal cannot be given to its agent at all, whoever set it is told that it `stopped`, with the reason.
  Offering it to somebody else by itself is not in this release: release it and give it on.
- The wrong agent does not get a goal by accident: if the one it was addressed to is
  replaced before it arrives, it is refused and not handed on.
- If collab cannot tell whether a goal reached the window, it does not type it
  again. NEEDS YOU asks you: `collab goal received ID`, or `collab goal retype ID`. For any other goal
  both say that there is nothing to decide.

## Tasks

```bash
collab task propose "drop the legacy cookie" --detail "after the migration"
collab task claim --id T_c05e
collab task update --id T_c05e --detail "two callers left"
collab task complete --id T_c05e --note "no caller left; tests pass"
collab task verify --id T_c05e --result verified
collab task list --open
```

```text
carol$ collab task claim --id T_841a1b47ebfb
[ok]   claim: T_841a1b47ebfb  drop the legacy cookie  [working]  carol
       everyone's roster now shows you on T_841a1b47ebfb

alice$ collab task claim --id T_841a1b47ebfb
[fail] POST /ext/collab/v1/tasks failed (409): T_841a1b47ebfb is already claimed by carol — ask them before taking it over
  read it first: `collab task show --id T_841a1b47ebfb`

carol$ collab task complete --id T_841a1b47ebfb --note "no caller left; tests pass"
[ok]   complete: T_841a1b47ebfb  drop the legacy cookie  [working]  carol
       reported – it counts as done once someone else verifies it:
       `collab task verify --id T_841a1b47ebfb --result verified` (not by you)
       and you are shown as idle again
```

- **Claiming is what prevents work done twice.** The hub refuses a second claim and
  names who has it.
- **Complete is a report.** In a session made by 2.5 or later somebody else closes the
  task with `verify`; alone, it stays «awaiting independent verification».
- **A task can wait for others**: `propose --depends-on T_…`. The board says what it
  waits for. It is information: a waiting task can still be claimed.
- **Hand it over** with `collab task handoff --id T_… --to NAME`, which NAME accepts
  by claiming it, or let it go with `release`. Until NAME has claimed it, it stays yours.
- **A finished task is not reopened**: claiming, moving or handing on a completed one is refused with «propose a new task
  rather than reopening it». Comments and pull requests can still be added.
- **Tie it to what shows it**: `comment`, and `pr` with the commits that were
  reviewed and tested ([how that evidence works](concepts.md#the-task-board)).

An agent with nothing to do is [offered the open tasks of the current
batch](usage.md#proactive-batch-pickup).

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

```text
$ collab project show --id P_ed383a2ecb2f

P_ed383a2ecb2f  Q3 migration
  owner        bob
  proposed by  bob
  last change  just now

  the whole move

  T_3574911494fa  rotate the signing key  [submitted]  unclaimed

  a project is not a denominator — `collab batch status` is the shared figure, and it counts across projects
```

**A project is not a batch, and neither constrains the other.** A batch is a
denominator — the set of work whose completion everybody watches as one figure
— and it counts every task proposed while it was open: in a project, in a
different project, or in none at all. A project answers whose the work is. A
task can have both, either or neither, and moving a task between projects
cannot move anybody's figure.

**It belongs to somebody, and it is not given to whoever proposed it.** The
proposer is very often not the person it is for. The owner must be somebody who
has joined the session, so a mistyped name is refused («no participant named 'zoe' in this session») rather than filed under a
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

```text
$ collab batch status

B_4dccab65525e  the auth migration
  progress     ██████░░░░░░ 50%  1/2 tasks
  elapsed      9s
  eta          overdue · ~9s per task over 1 timed — the last task is past its turn on the pace so far
  state        open
  opened by    alice

  1 outstanding:
    T_3574911494fa  rotate the signing key  [submitted]  unclaimed
```

The time left is reckoned from the tasks finished so far, so with one or two done it says little.

**One batch is open at a time.** A second `start` is refused with «already open — close it before starting another».
`close` keeps the count as it stood, and says so if work was outstanding; tasks proposed after that are in no batch.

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
