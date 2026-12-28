# Orchestration protocol

How one participant asks another machine to do something, and what stops that
from being a way to run a command there.

This page is the contract. The code that enforces it is
`src/collab/orchestration_schema.py`, and every example below is validated
against that module by `tests/test_every_operation_kind_has_a_schema.py` – an
example that stops validating fails the suite, so this page cannot drift from
what the hub accepts.

It describes the whole design. **What a given build accepts is narrower**: the
hub refuses a kind that is not in `ENABLED`, with `kind_not_enabled`. In this
build that is `launch.request`, `launch.status`, `wake.request`,
`wake.status`; the goal kinds – `goal.set`, `goal.revise`, `goal.split`, `goal.cancel`,
`goal.ack`, `goal.progress`, `goal.complete`, `goal.release` and
`goal.verify`; the intake kinds – `intake.create`, `intake.claim`,
`intake.clarify`, `intake.respond`, `intake.ready` and `intake.cancel`;
`assignments.pause` and `assignments.resume`; `checkpoint.promise`;
`review.finding`, `review.resolve`, `followup.sent`, `recovery.attempt` and
`review.assign`; `dispute.open`, `decision.record` and `decision.reopen`; and `budget.reserve`,
`budget.settle` and `budget.release`. A
launch aimed at another machine goes to the one station there its owner opened
to remote launches (below); a wake aimed at another machine is refused.

A goal changes only against the revision its author saw. A revision decided
against an older one is not applied: it is kept as a proposal and answered
`conflict`, and a revision that puts back an earlier version without new
evidence is answered `dispute`. Competing cancellations cancel once; the second
is answered `already_cancelled`. Only a goal's target reports on it
(`goal.ack`, `goal.progress`, `goal.complete`), and somebody else verifies it.

A revision kept aside as a `conflict` or `dispute` is delivered only to its two
parties – the participant who sent it and the author of the revision it
collided with – live, in history, on replay and in the snapshot; the room does
not see the losing text. A reversal is excused only by evidence no earlier
revision of that goal has cited: one item excuses one flip. Each participant
may have at most a hundred edits kept aside; past that its new one is refused
with `proposal_cap`, and nobody else's is removed to make room. A kept-aside
edit ends when the goal moves past the revision it was made against, or when
either of its two parties withdraws it.

**A task's words are kept the same way, and nothing else of a task is.** On the board, a change may name the
`revision` it was decided against; where the task has changed since, it is refused with 409 (`stale_revision`).
A claim, a completion, a filing or any other change ends there. An `update` of the title or the detail alone is
refused too, and its words are kept aside: the answer carries `proposal_id`.

- **Whose edit is kept:** the task's owner's, and that of whoever proposed it, who could change its words until
  somebody claimed it. Anybody else's is refused and not kept.
- **Who sees it:** its sender and the task's owner; where the sender owns the task or nobody does, its sender and
  whoever changed the task last. Each only while they are in the task's room. They read it on the task
  (`GET /ext/collab/v1/tasks`, `proposals`); the other one is told once, by a notice that carries ids and no words.
- **Who ends it:** either of the two withdraws it, as with a goal's. One of them who may change the words now takes
  it with `update` and `proposal: ID` and no words of their own. It is applied once and changes the words only,
  not the state; taken again it is `404` (`unknown_proposal`). Its sender may withdraw it from outside the task's
  room too, and has its id, and no more, in the snapshot's `proposals`.
- **When it ends by itself:** when the words change, the task changes hands or it is finished. Its sender is told so
  once, by ids. An edit of the detail that lacks a rejection's note which the detail has now is not kept.
- **How many:** they count towards the same hundred as edits of goals.

A client that reads no operations is refused as before; nothing of its own is kept and it is told of nobody's.

## Who does what

- **Anyone may propose.** A human, an agent or a reasoner decides something
  should happen and writes an operation.
- **The hub records.** It checks who is asking, the session's policy and the
  revision the request was made against, then commits the operation, the state
  it changes and the event that announces it together, in one order.
- **The target machine executes.** Only the daemon on the machine where a CLI
  lives starts it, wakes it or delivers anything to it – from that machine's own
  settings.

A recorded operation is an agreement that something should happen. It is not
proof that it did: the executing daemon reports that separately, and where it
cannot tell – a crash after starting a process and before writing that down –
the honest state is `uncertain`, which is held for reconciliation and never
retried blindly.

## An operation

<!-- validate: op -->
```json
{"op_id": "op_7f3a9c2170814c25be66eef1130897ad",
 "kind": "wake.request",
 "session": "s_793f",
 "target": {"participant": "p_friday"},
 "body": {"reason": "review", "brief": "Review the open pull requests in this repository and report findings to the room."},
 "ttl_seconds": 300}
```

| Field | Meaning |
|---|---|
| `op_id` | Made once by whoever decides to ask, stored before the request leaves, reused for every retry of that decision. A second deliberate request gets a new one, even with the same text |
| `kind` | One of a closed list. An unknown kind is refused |
| `session` | The session it belongs to |
| `term` | The hub's leadership term the request was made under. Defaults to 1 |
| `expected_revision` | Required by the kinds that change a revisioned record. A stale one is never applied over newer work: a goal's new words are kept as a proposal, and so are a task's; any other change of a task is refused |
| `intake` | The request this came from, once that request is ready (`id`, `revision`) |
| `target` | `participant`, and for an exact thread `thread` plus `generation` – the scoped handle the receiving daemon issued, never a provider's own id |
| `body` | Fields of that kind, and only those |
| `ttl_seconds` | How long it stays valid: 1 to 3,600, default 300 |

When you press `s` to give a waiting goal to an agent, the dashboard sends a
`wake.request` with `reason` set to `human`, the `goal_id` and its `revision` in the body.
The station checks that this revision still waits for that participant. A missing
or stale revision gives the agent nothing, even if the agent is already running.

**The issuer is not a field.** The hub takes it from the authenticated request,
and stamps the sequence number and the time itself. A request that names its
own issuer is refused.

**Every body is closed.** A field the kind does not define is refused, so there
is nowhere to put an executable, a working directory, an environment or a
credential. A launch names a team slot or a kind of agent and a brief:

<!-- validate: op -->
```json
{"op_id": "op_11be4c9d2f3a4b6c8d7e6f5a4b3c2d1e",
 "kind": "launch.request",
 "session": "s_793f",
 "body": {"agent_kind": "codex", "brief": "Review the open pull requests and report findings.", "reply_room": "general"}}
```

Which program that is, with which arguments, in which directory and with which
permissions is decided on the target machine from its own launch profile.

## Retrying

An `op_id` is unique within a session. The hub records who issued it and a
digest of its content, and answers a repeat from that record.

| Sent again | Result |
|---|---|
| Same `op_id`, same issuer, same content | The recorded outcome, returned again with `"replayed": true`. Nothing happens twice |
| Same `op_id`, different content | Refused with `op_id_reused`. The id says «the request I already made» and the content disagrees |
| Same `op_id`, another issuer | Refused with the same `op_id_reused`, so the second issuer learns nothing about the first one's request |
| New `op_id`, same content | A second deliberate request |

A refusal is definitive: the client must not send that operation again. No
answer at all – a server error, a dropped connection, a reply that broke a
bound – is not a refusal, and the client sends the **same** operation again.

**Where a goal comes from.** A request for new work is an *intake*, refined
in private between its requester and one handler (`intake.create`, `claim`,
`clarify`, `respond`, `ready`, `cancel`). Only the participant that made the
request answers its questions – a handler's guess, a worker summary or a
timeout cannot – and the handler marks it ready with the brief it settled: an
objective and acceptance checks at least. A goal is set or revised only from a
READY intake revision, by the request's handler, carrying EVERY field the brief
settled (objective, checks, scope, dependencies, budget, ownership) unchanged –
who does it is named then, not in the brief – and at most one goal comes from
each revision. A request is about one goal: the one it set, or the first it
changed. Whose goal a revision may change is said under
[Changing somebody else's goal](#changing-somebody-elses-goal). A request whose goal
was cancelled may set a new one; a ready brief is settled: a different one is a
new revision. Changing only who holds a goal is not a change of what is done:
a revise that names a new target and touches no other field needs no request,
under the same permission and release rules. The gate guarantees a settled brief that cannot change on its way to a
goal; it does not guarantee a second party – a requester may handle its own
request, and its ready event then says `self_refined: true`; a launch or wake that names a
goal names one that came from an intake. Every intake event reaches only the
requester and the handler; a request addressed to the team and not yet claimed
is listed – its id and who asked, never its words – to participants that read
operations, so one can claim it. No event carries a request's words: the
`intake.create` event says that a request exists, from whom and for whom, with
`text_withheld: true`, and the words are served only by `GET /intakes/{id}`, to
the requester and to the handler once it has claimed – so a participant a
request is addressed to reads nothing of it until it claims. A material change is a new revision of the
same intake (`supersedes`; `collab intake change`), and its handler is told once; a reply to an older revision is refused, a question
answered twice keeps its first answer, and a cancelled request never revives.
The same command typed again while the request is open is that request and not a second one, in two
places at one moment too. Two of Collab's processes that show a request's lines at one moment may show one line twice.
A goal set before intakes were required stays: it can still be reported,
verified and cancelled, but revising it needs a ready intake, because a
revision is new agreed work.

**A rejected report.** `goal.verify` with `rejected` opens the goal again at the same
revision. The daemon of whoever made that report puts one line before its agent: who
rejected it, their note quoted as data, and whether the session's `retries_per_task` leaves
a retry. That limit is said and not enforced.

**Versions.** A client's hello offers, as `orchestration`, the highest
operation-contract version it reads; the hub serves it in the highest version
both have and says which in the join answer (`orchestration.negotiated`,
beside the versions it reads and the kinds it executes – also on the
unauthenticated `/compatibility`). A client that offers none is served none:
it is never sent an operation and may not submit one. An operation in a
version above the negotiated one is refused `version_not_negotiated`.

**Reading what was recorded.** `GET /ext/collab/v1/ops/feed?after=<cursor>`
returns the operation events this reader may see after the cursor, each with
its ledger outcome, from the committed log. An operation is durable before it
is published, so a reader that crashed, lost its live feed, or was talking to
a hub that died before fanning out resumes from its stored cursor and misses
nothing – and sees nothing twice. `cursor` moves past events the reader may
not see; `committed_seq` is where the log ended when the page was read.

**What collab's own client does.** Every request that a command gets as far as
making is written to the participant's outbox (`operations.db`) before it is sent.
A command that first has to read the policy, the goal or the dispute from the hub –
each `collab goal` command that sets, changes, verifies or releases, `collab dispute open` and
`reopen`, `collab decide` – keeps nothing when the hub does not answer that, and says
that the request was not sent, or that nothing was: run it again when the host is back. A holder's
[report](#a-report-typed-while-the-hub-does-not-answer) is the exception, and is kept. For a request that was made,
the command makes one attempt; the participant's listener sends it again – the same op_id,
backing off from 1 s to a minute, or after the `retry_after` of a 429 – until
the hub answers for good: recorded (or `replayed`), a refusal, or `expired`.
The outbox holds at most 1,000 unanswered requests or 4 MiB of them; past that
a request is not queued, the command says how many wait and for how long, and
exits non-zero. **What waits is not all delivered after a long cut.** A request that
does not say otherwise lives for five minutes from when it was made, and the hub takes
24 requests and 96 reports a minute of one participant. What is over by then is
`expired`, and its sender is told so, in one line where there are more than three. Requests reach this machine's station from the feed above,
paged from a cursor kept in the same file, at start, after every reconnect and
whenever a request of ours arrives; a row whose ledger answer was pruned
(`outcome: null`) is passed, never run. The station's journal claims each
op_id once, so a request handed over by the command and again from the feed
runs once. A request in a contract version or kind the hub did not agree at
join is refused before it is queued.

**When the host that recorded it had lost the session.** A host started from a backup made before a handoff records requests until it
hears of its successor. As it lets go it puts an event `former-host` on the open feeds, without an id: `{session, term, to, ids,
signature}`, at most 200 ids of the reader's own requests, signed with that host's signing key. The first may have `others` too, for what is in
no outbox: `{kinds: {messages, comments, tasks, files, projects}, first, last}`, how many of the reader's own there are and between which
times, in seconds. collab's client shows that once, in words of its own, if the host had proved that term and key on the feed it came by; it
drops every kind it does not know, a count under 1 or over 100,000, and all of it where a time is none. Files are those that the reader shared, tasks and projects those that it changed in any way. A fourth count of one
host within a day is dropped. The ids in the same event are taken in whatever the count is. A reader that does not know the event
passes over it. collab's client acts on it only for a request that its outbox has as recorded by a host that had proved that term and
that key. Its entry is then `former_host` and no longer `recorded`, its person is told once, and `collab again ID` sends the same
operation. If the session's host has it, it answers `replayed` until an hour past the operation's expiry, and `410 expired` after that; either way
nothing is done twice, and collab says that the session had it already, whichever way the operation was sent again.

When every reader has had that event, it puts more, of the name `former-host-words`, with the messages and comments that the reader itself had
written there since: `{session, term, to, telling, since, words, signature}`, signed as `former-host-words` with the same key. `telling` is 16
hexadecimal digits, and stands beside `others` in the first event as well. `since` is the number of the last event that this host knew the
session to have; from there on both hosts number by themselves. Each of `words` is
`{kind, from, seq, at, text, room, private, to_id, to, thread, held_s}`, where `kind` is `message` or `comment`; a comment has `subject`
(`task` or `project`) and `about`, its id, besides. At most 1,000 and 2,000,000 characters for one reader, in events of about 128 KiB, put to all
readers in turns within the host's last two seconds; what does not come is in the count alone.
collab's client believes them only from the host whose term and key were proved on that feed, and drops each that names another
author. It takes what came with a `telling` off the count of the same one, tells of the words by a line of their own, whether it found them in the session or not, and shows all of them
([state and storage](state-storage.md#your-own-words-given-back)). It sends none again. A reader that does not know the event passes over it.

The route is `POST /ext/collab/v1/ops`. It accepts at most 32 KiB, enforced
while the body streams, and waits at most 5 seconds for it.

| Answer | Meaning | What the client does |
|---|---|---|
| 200 | Recorded, or already recorded (`"replayed": true`) | Nothing more |
| 4xx with a code | Refused | Never sends that operation again |
| 403 `orchestration_not_advertised` | The participant joined with a client whose hello did not say it reads operations – it would never be shown what became of its request | Rejoins with collab 2.5 or later |
| 403 `no_ready_intake` | A goal set or revised without naming a ready intake | Refines the request first |
| 409 `requester_gone` | Whoever made the named request has been removed from the session: no goal is set or revised from it | If the work is still wanted, makes a request of its own |
| 409 `report_taken_back` | `goal.verify` of a goal that was changed or given on after it was reported; it names whose change that was | Waits for its holder's next report; `superseded` in the goal's record has the one before |
| 409 `intake_not_this_goals` | The named request is about another goal, the one it set or first changed | Makes a request of its own for this goal |
| 409 `intake_not_ready`, `intake_mismatch`, `intake_used`, `goal_without_intake` | The named intake revision is not ready; the goal does not carry its brief unchanged; a goal already came from it; a launch names a goal that did not come from an intake | Refines or re-reads the request |
| 409 `version_not_negotiated` | The operation's contract version is above the one this participant negotiated at join | Re-joins with a client that offers that version |
| 409 `revision_cap` | The goal already has 1,000 revisions | Sets a new goal |
| 409 `legacy_session` | A goal operation in a session that has no orchestration mode (one created before 2.5.0) | Nothing; such a session keeps the rules it was created with and takes no goals |
| 410 `expired` | The request, or the request a status refers to, is past its retry window | Nothing; a new deliberate request needs a new id |
| 409 `proposal_cap` | A hundred of this participant's edits, of goals and of tasks' words together, are already kept aside unresolved; nobody else's are ever removed to make room | Withdraws some (`DELETE /ext/collab/v1/proposals/{id}`), or revises against the current revision; an edit also ends by itself when the goal moves past the revision it was against, or the task's words or owner change |
| 429 `rate_limited` or `ledger_full` | Later, not never; `retry_after` says when | Sends the **same** operation again after that |
| 5xx, or no readable answer | No answer | Sends the **same** operation again |

Each issuer may record 24 requests and 96 statuses a minute – a full team of
eight starts once, each launch retried once, with room for its status reports.
A recorded operation can be answered again for an hour past its expiry; after
that only its id is remembered, for a week, so a very late retry is refused
instead of being taken for a new request. The event that announced it stays in
the session's history throughout.

`ttl_seconds` is left out of the digest, so a client that recomputes the
remaining lifetime on a retry is still recognised as repeating itself.

## What the executing daemon reports

<!-- validate: op -->
```json
{"op_id": "op_8421aa02c0de4f1e9b7a6c5d4e3f2a1b",
 "kind": "launch.status",
 "session": "s_793f",
 "body": {"of": "op_11be4c9d2f3a4b6c8d7e6f5a4b3c2d1e", "state": "joined", "participant": "p_codex2", "attempt": 1}}
```

`state` is one of `requested`, `reserved`, `started`, `joined`, `failed`,
`uncertain`, `unavailable` and `needs_local_action`. A failure carries a `class`
(`rate_limit`, `auth`, `missing_cli`, `no_profile`, `denied`, `capacity`,
`stale_target`, `timeout` and so on) and never the text a program printed.

A status is accepted only from a party to the request – the participant that
issued it, or the participant it names – and only while that party is on the
machine that owned the request when it was committed. Anybody else is refused
with 403 `not_owner`: the machine is something each client reports about
itself, so it is never the only thing checked. Once the request has expired, only the states
that close it – `failed`, `uncertain`, `unavailable`, `needs_local_action` – are
still accepted; a late «started» for a request nobody is waiting on is refused.

**Which machine a participant is on is a routing fact, not a security boundary.**
A participant reports its own machine, so the hub's check keeps honest clients
from misrouting and proves nothing about a dishonest one. The executing daemon
checks again, locally, before it acts.

Locally the daemon keeps a journal entry per operation with its own states:
`queued`, `reserved`, `submitted`, `acknowledged`, `failed` and `uncertain`. It
reserves the entry durably **before** it calls anything, and rechecks the term,
cancellation, revision, expiry, target and local permission immediately before
it acts.

## Goals

A goal revision, as an operation and as the committed record the hub returns:

<!-- validate: op -->
```json
{"op_id": "op_c41d9e8f7a6b5c4d3e2f1a0b9c8d7e6f",
 "kind": "goal.revise",
 "session": "s_793f",
 "term": 4,
 "policy_revision": 3,
 "intake": {"id": "in_23", "revision": 2},
 "expected_revision": 1,
 "target": {"participant": "p_codex1", "thread": "th_4c", "generation": 5},
 "body": {"goal_id": "g_02", "objective": "Check reporting totals", "acceptance": ["Attach the test result"]},
 "ttl_seconds": 300}
```

<!-- validate: goal -->
```json
{"goal_id": "g_02", "revision": 3, "issuer": "p_friday",
 "intake": {"id": "in_23", "revision": 3},
 "target": {"participant": "p_codex1", "thread": "th_4c", "generation": 5},
 "objective": "Make the reporting job pass against the ledger tables",
 "scope": {"paths": ["reports/**", "tests/reports/**"]},
 "depends_on": ["g_01"],
 "ownership": {"worktree": "wt-reports"},
 "acceptance": ["tests/reports green", "q3 totals unchanged"],
 "budget": {"turns": 20, "deadline": "2026-12-17T12:00Z"},
 "native": "structured-instruction"}
```

`ownership.worktree` is a label the receiver resolves to a place of its own. It
is not a path: the sender does not know, and may not choose, where work happens.

### Reading goals

`GET /ext/collab/v1/goals/{id}` gives one goal. `GET /ext/collab/v1/goals` lists, in the same shape, every goal the reader may read that has not ended (`active` or `reported`), the newest set first: `{goals, more, next, served_at}`. It holds at most 200 goals and 1 MiB; `more: true` says it was cut, and `next` is then `{at, id}`, which `?after_at=<at>&after_id=<id>` takes to list the goals behind them. A goal keeps its place whatever happens to it, so none is on two pages, and one is on neither only if it was set after the first: its event is on the feed. Who may read a goal is the same in both. `served_at` is the hub's clock at that moment. Every time on a goal is the hub's too, so a reader compares them with it, not with its own clock.

### A goal's state

The `state` the hub serves is one of four:

| `state` | Meaning |
|---|---|
| `active` | It is being worked on, or waits for its holder. A new revision or a rejected report returns a goal to this state |
| `reported` | Its holder sent `goal.complete`; it waits for somebody else to verify it |
| `verified` | Somebody else confirmed the report. Final |
| `cancelled` | It was cancelled. Final |

`stage` is separate: it is the holder's latest `goal.progress` or `goal.ack` stage.

### Changing somebody else's goal

In a shared session any participant may revise any open goal, a guest the host's included. It makes a request, settles it – its own, if it likes – and names it in `goal.revise` beside the goal and the revision it read:

- **What the policy bounds.** The hub refuses the change while the session is paused (`paused`), where the policy's `kinds` leave `goal.revise` out (`kind_not_permitted`), when it was decided under an earlier policy (`stale_policy`), and in single-orchestrator mode from anybody but the orchestrator (`not_orchestrator`). Repositories, excluded paths and tags that need a person are checked by the machine that does the work, against its own three layers. A change of words widens none of them.
- **What goes with it.** A goal carries what its request settled and nothing else, so whatever the goal had and the new request does not say – `depends_on`, `scope`, `budget`, `ownership`, `subagents` – is gone. `GET /goals/{id}` shows each beforehand, the answer and the event name them in `dropped` (`depends_on` also where only some of it went) and, where one is settled otherwise, in `altered`, and `collab goal revise` and `collab goal set` refuse until they are settled again or let go with `--drop`. No command settles a `scope`, a `budget` or an `ownership`: the refusal says so.
- **What it does not give.** A goal that was given to somebody stays with them: a new `target` needs a release, as ever. (The session's own goal was given to nobody, and may be given with the change.) Whoever changed it may not split it: that is for its holder and for whoever handled the request that SET it. A request that is not one's own, or that is not there, is `unknown_intake`, one answer for both.
- **Who is told.** The holder's daemon hands over the new words, under the name of whoever changed them. The answer and the event have `changed_for`, the participants whose words they were: whoever handled the request that set the goal, and whoever wrote the words that were replaced – not whoever has only given the goal on since – without the holder and without whoever made this change. Their daemons say it once. Who ASKED for the goal is not named: that is between a request's two parties.
- **Whose the words are** is `words_by: {by, revision}` in the goal's record; `author` is whoever made the last revision, a hand-over among them. `collab goal show` names whoever changed the words last, and says so where that is the goal's holder.
- **By whose checks it is verified.** Any member may change the checks, the holder and whoever verifies included, and nobody is refused for it. So it is said: `checks_by: {by, revision, side}` stands in the goal's record, in the answer and the event of `goal.verify`, in its row of the timeline, and in the question that asks somebody to verify; `side` names which of `holder`, `reporter` and `verifier` that is, the agents launched by them or for them counted with them. It is there once somebody has changed the checks, and for a part from its first revision, since its holder may have written them. The event of the change has `checks_changed`, and `by_holder` where the holder's side made it.
- **A goal that is reported** may be changed too, or given on. Its author says `over_report: true`; without it the change is kept aside (`conflict`, `was: reported`), since a report makes no revision and may have come after the goal was read. The report is kept as `superseded` with its evidence and counts no longer: the answer and the event say `was: reported`, the holder is handed the goal with the reason, `taken_from` names whoever had reported it and whoever set it where the goal is given on and its words stay, and `goal.verify` is refused `report_taken_back`, naming whose change it was. A part that was reported and is cut to other words by a new split is the same, and says `was: reported` among the split's `parts`.
- **What starts again.** The counts of a revision do: reports sent back, promises, the reports' budget. But a change from the holder's own side takes its rejections and its promises not yet kept along with it, a new split among them; so does letting the goal go and having it again on the same side. That side is the holder and the agents launched by it or for it: not whoever launched the holder, nor another agent of the same machine.
- **What becomes of a disagreement.** A change names the revision its author has read (`expected_revision`); made against an earlier one it is kept aside (`conflict`). A change that stands ends an open dispute over the goal, whoever made it. Words that the goal had before, sent again without new evidence, open a dispute (see [Decisions](#decisions)).

`collab goal revise ID --intake ID --revision N [--drop] [--over-report] [--pr NUMBER] [--commit SHA] [--reason TEXT]` sends it. `collab goal set --intake ID` stops too, where another request changed the goal since, until `--revision` says which one was read. `collab goal give ID --to NAME` takes `--over-report` too. `collab goal complete` stops where the words changed after they were put before the agent here, and where they changed and nothing was put before it here, until `--revision` says which ones the work is for; the hub's answer to a report has `words_by: {by, revision, at}` where the words were ever changed.

### Who holds a goal

- **The session goal.** A goal with no `target.participant` is the session's goal. There is one open at a time: a second is refused `session_goal_exists`, so revise the first instead. A goal with a target is that participant's.
- **Changing hands.** Naming a different target in `goal.revise` moves the assignment only after the current holder has let go:
  - it sent `goal.release` for the current revision, or
  - it was removed from the session.

  Until then the revision is refused `not_released`. Naming the participant that already holds the goal, and changing nothing else, is refused `already_holder` and makes no revision. One that names nobody and changes nothing is refused `nothing_changed`; a new `reason` alone is not a change. Naming another thread or generation of that participant is a change, and is accepted. Silence is never a release: an agent that has gone quiet may still be writing.
- **A late receipt takes nothing back.** The holder's listener says `stored` and `submitted` (`goal.ack`), and these can wait on its machine while the agent's own report goes at once. One that arrives after `started`, `working` or `blocked` on the same revision by the same holder is noted and leaves the stage as it is; `stored` never replaces a later stage. `submitted` does follow `stopped` or `uncertain`, when a goal is typed again.
- **A late result from a former holder.** It is kept as evidence (`late_evidence`). It does not close, move or change the current assignment.
- **A cancel with work under way.** If the holder had reported `started`, `working` or `blocked`, the cancel leaves its assignment **unresolved**. It stays unresolved until the holder reports how the work ended: `goal.progress` with `stopped`, `finished_anyway` or `uncertain`, on the revision it was working. That report is accepted after the cancel and answered `reconciled`. A cancel before any work simply ends the assignment.
- **What a goal waits for.** `waits_for` in its record, and in the answer to `goal.set` and `goal.revise`, lists what keeps it from being put before its agent: a goal it `depends_on` that is not verified (`dependency`), or its holder's open goals, where the policy's `concurrent_goals_per_agent` (3 unless it says otherwise) is reached (`holder_busy`). A holder's goal stops counting when it is reported, released or cancelled, or when its holder reports it `stopped` or `finished_anyway`, as its daemon does of a goal it refused to hand over. The hub says it; the holder's daemon holds the goal. A daemon of an older release does not ask, and types it at once.
- **An agent's own user does not wait behind strangers.** The number is for everybody together, first come first served. The order goes by whoever GAVE the goal to its present holder, never by who changed its words: only a release and a give move a goal in it, and a change of the whole moves none of its parts. A goal given by the holder's own party is held only behind other goals of that party, and may be open past the number, one at a time. A stranger's goal is passed by three goals of that party at the most: then it has the next turn at that one place, unless strangers have as many goals open as the number itself. The own party is the holder itself, whoever asked for it to be launched, and all that the same member asked for, by the hub's record of launches; an agent asked for by an agent counts with whoever asked for that one. Whose machine it runs on does not count here. A part of a goal counts as set by whoever set the whole. An orchestrator that its person joined by hand, beside an agent joined by hand, is **not** known to the hub as its party: for those two this rule does nothing. That is where two things part ways: whose voice an agent hears as its user's is decided on its own machine, from files the hub never sees; who shares a party is the hub's knowledge, from launches alone.
- **Which of a holder's goals is the active one.** `place` in a goal's record: `{standing, n, of, active}`. `standing` is `active`, `ready` or `held`; `n` of `of` is its number in the holder's order; `active` is the active goal's id. Begun goals come first, the first begun first, then those that may be handed over in the order they were given, then the held ones. The active one is the first that is neither held nor `blocked`, `stopped`, `finished_anyway` or `uncertain`; there may be none. It is worked out from the hub's records: an agent that turned to its second goal is still said to be at its first. Null for a goal nobody holds, or one reported or ended.
- **Sub-agents of its holder's own.** `subagents: true` in a request's settled brief (`intake.ready`), and so in the goal, puts one sentence of Collab's into the line that brings the goal: «You may use your own sub-agents for this; their work is yours to check and to report.» Without it nothing is said, and the agent does as it does by itself. It gives no leave: by their documentation a sub-agent of Claude Code or of codex works under its parent's own permissions; for the Antigravity CLI that is not stated. To Collab a sub-agent is nobody: it has no name in the session and takes none of the holder's places, and its holder reports and answers for its work. Collab starts none, and switches no «teammates» on. Nobody's own sub-agents are limited unless somebody says so. A session whose policy sets `children_per_agent` (how many at once) or `delegation_depth` (how deep), or a machine that sets `delegation_max_children`, bounds the agents Collab launches there, by the narrowest number; a new session's policy sets neither. For Claude Code by its own two environment variables, unless its person set them; for codex, the Antigravity CLI and every other nothing is set. **A bound that does not hold is said.** Each participant publishes `delegation: {native, bound}` in its capabilities, `bound` only while one is stated: `applied`, which means that Collab launched this agent with the two variables and that it still runs (that a real Claude Code takes them is not shown). It is the word of the agent's own machine; `unsupported` for a CLI that Collab has no way to hand it to; `not_applied` for a Claude Code agent that its person started, or that was launched with a wider figure or before the bound was set, and once the launched one has ended. `collab mode` names them under the bound, and `collab who` under the roster; of a participant that publishes nothing it is said that it is not known. A figure that a person set wider in their own environment stands, and is `not_applied`. Known to start sub-agents of their own are Claude Code (seen in a real turn), codex (by its documentation) and the Antigravity CLI (by its tool list; not tried). **A goal that asks for sub-agents and is held by a CLI of which Collab knows none** is answered with `subagents: "unsupported"` at `goal.set`, `goal.revise` and for a part: its holder does the work itself. **How many run is counted for a Claude Code agent that Collab launches**, for its person alone: HEALTH says «2 sub-agents of its own», and NEEDS YOU those that were still running when it ended; Collab ends none. For that it is started with `--settings` and a file in its participant's own folder that holds three of the CLI's hooks; nobody's own settings are written to, and the hooks, status line and settings of its person hold beside it. Not counted: an agent started by hand, one whose launch profile has `--settings` of its own or runs another program than `claude`, and other CLIs. One that its person stops from `/tasks` is counted until that turn ends. Measured on 2026-12-22, one turn each, with Claude Code 2.1.355 and `claude-haiku-5-5`: under a bound of one at once the second of two sub-agents was refused, and the agent started it again when the first had ended; and on that sentence, with a task of two very small files, the agent started none and said why. The CLI's own `--no-session-persistence` did not keep it from writing a record of the sub-agents under its configuration folder. Not measured: whether an agent delegates on it when the work is larger, how often, and whether the bound on depth holds. `delegate.request`, one participant asking another's agent to delegate, is refused (`kind_not_enabled`): give the goal with this word instead.
- **A goal in parts.** `goal.split` cuts a goal into 2 to 16 parts, all or none: `parts: [{part, objective, acceptance, after, to, subagents}]`, with `expected_revision`. Its holder sends it, or whoever handled the request that set it. Each part is a goal of its own, with the parent's `intake`; `part_of: {goal, part, revision}` in its record says what it was cut from, with `settled: true` once a request of its own has changed its words, and `parts` in the parent's lists its own. `after` names other parts or existing goals; `to` a holder. A part is not split again (`part_of_another`). A goal may have had 64 parts in all, those of earlier splits counted (`too_many_parts`). Whoever may read the goal may read its parts.
  - *The parent revised:* a part that nobody has begun waits (`parent_moved` in `waits_for`) until the parent is split again, by the same names: same words, kept; other words, revised; no longer named, cancelled; new, made. A verified part is never taken back. Split twice at one revision, the second is refused `already_split`. A revision that only changes the parent's holder moves no part.
  - *Its end:* `goal.complete` on the parent is refused `parts_open` until every part is verified or cancelled; then the whole is reported and verified as one. Cancelled, it takes its open parts with it; the answer and the event name them in `parts`, and in `left_waiting`, each once for whoever set it and once for whoever changed it last, the goals that wait for the whole or for one of them (`for`). A split that drops a part names in `left_waiting` those that wait for it.
  - *No circle by way of a part:* the whole waits for its parts, and each part for what the whole waits for. A dependency that would close a circle so is refused `dependency_circle`, at a split and at any revision.
  - *`to` for a part that is there already:* one that nobody holds is given to them (`did: given`, at a new revision); one that somebody else holds is refused `not_released`, and nothing is split.
  - *Meanwhile:* a parent with open parts takes none of its holder's places if its HOLDER cut it. Cut by whoever handled its request, it goes on taking its place, as if it were whole, until its parts are done or its holder releases it. What such a parent needs to be done – its parts, and what those depend on – does not wait behind it, up to twice the policy's number. The parts of either wait for whatever the parent waits for itself.
- **A goal nobody holds.** `unheld` in a goal's record is `{why, since, generation}` while its holder has `released` it or was removed (`holder_removed`), and null otherwise: a holder that is silent, stalled or away still holds it. `held_before` lists everybody who held it and does not now, the last first: who let it go, was removed, or was chosen by a daemon and overruled. No daemon chooses any of them for this goal again. One reviewer looks after such a goal: whoever told the hub that nobody holds it, for as long as that one reviews and is present, and otherwise the one that is drawn among the reviewers. A reviewer that comes later takes nothing over while it is there, and the line for a person stays at its machine. Each reviewer that takes over, because the one before went or reviews no more, tells its own person, so the line can stand at several machines; the same person is told once for that evidence. Where another is drawn although that one is present – its listener was started again and has the finding no longer in its memory –, it leaves the goal alone until the issue is a quarter of an hour old by the hub's time, and then looks after it. A message in a thread that waits for its answer, and that nobody has asked about yet, is looked after in the same way.
- **A daemon's choice of its next holder** is a `goal.revise` with a `target` and `chosen: {generation, why, …}`, and nothing else. The hub decides inside the commit, so of any number at once one is made; the others are refused `already_chosen` and no edit is kept aside. Also refused: `left_to_a_person` in the first two minutes after a release, `held_before`, `reassigned_enough` (past `after_failed_reassignments`), `not_open`, `bad_choice` for one that changes anything else or whose `target` holds more than `participant`, and `assigning_off` unless the policy's `assign`, or the chooser's own in its capability document, is `running` or `start`, and where the policy's, the chooser's or that of the participant it names is `off`. No daemon sends one unless the policy's `assign`, or its own machine's setting, was switched to `running` or `start`. The policy's `start` starts no agent on a machine whose own setting does not say `start`: there it counts as `running`. The goal keeps its author, and `chosen` in its record says who chose, when and on what. A participant giving a goal on sends no `chosen` and meets none of these.
- **A choice refused `assigning_off` is made again for a minute.** The hub goes by what a machine has published, and that can be some 15 seconds behind the setting its owner has just changed. The daemon then chooses again at its next review pass, with a new operation. A refusal that comes 60 seconds or more after the first is the last: the goal is put to a person at once, and the line gives the reason.
- **Any member overrules it.** A goal that a daemon chose and nobody has begun can be given to somebody else by any member that may give goals, without its holder's release, the one exception to «released first». That is meant for a person, and the hub cannot know that it is one: a program of any member can do it, and so can whoever released the goal. It gives nobody more than they had, since before the choice any of them could have given the goal to anybody. A daemon's own choice never overrules another's; the answer has `overruled: {holder, generation}`. Nor can one that its holder has cut into parts. «Not begun» is what the hub was told. If the goal was typed a moment ago and that report is still on its way, the new `goal.revise` goes through and two agents have read the goal. The first is then told once: «goal … is no longer yours: "NAME" gave it to somebody else. STOP WORK ON IT now …». One that was never typed the goal is told nothing.
- **Left for a person.** `goal.release` with `leave: true` (`collab goal release ID --leave`): no daemon chooses its next holder (`left_for_a_person`), and `unheld` says `left`. Let go again without it, by a later holder, it may be chosen as before.
- **A dependency that nothing could meet is refused**, at `intake.ready` and at the goal: `dependency_missing`, `dependency_cancelled`, `dependency_circle` (itself included). One cancelled later is still waited for; the answer to that `goal.cancel` names the goals left waiting and who set them (`left_waiting`).
- **Past the policy's numbers nothing is refused.** `goal.verify` with `rejected` answers `sent_back: {times, allowed}` (`retries_per_task`), and a goal given on more often than `reassignments_per_task` answers `reassigned: {times, allowed}`: a person is told.
- **Verification is per revision.** A report made against an older revision cannot be verified as the current one: a revision clears the report, and a `goal.verify` naming the old revision is refused `stale_revision`.

### When reports flood

A subject is a goal revision for `goal.progress`, or a request for `launch.status` and `wake.status`. Each subject has three report budgets, and no one of them can spend another:

| Reports | Events written per subject |
|---|---|
| Ordinary reports (`started`, `working` and the like) | The first 256. The 256th carries `outcome.notice`: «further reports on this subject are recorded without events». |
| `blocked`, the stage that waits on a person | The first 64, however many ordinary reports came before. The 64th carries its own notice. |
| True endings: for goal progress `stopped`, `finished_anyway`, `uncertain`; for status reports `joined`, `failed`, `uncertain`, `unavailable`, `needs_local_action` | The first of each ending. A repeat of the same ending is not written. A different ending is. |

Delivery acks (`goal.ack` `stored`, then `submitted`) are written once each per revision and holder, whatever else was reported. A second `goal.complete` with the same evidence is answered `already_reported`; with different evidence it is a correction (`report_corrected`), and `GET /goals/{id}` shows the latest report to its verifier.

So one goal revision writes at most 256 + 64 + 3 progress events. Measured under an alternating flood, that is about 240 KB of log.

A report past its budget is still applied: the goal's stage still moves. It is answered `noted_quietly` with `quiet`, which says why, for example «applied, not written to the log: 64 blocked reports already recorded for this revision». `collab goal show` repeats that line for the current revision.

A new revision starts new budgets. In a shared session any member may revise a goal, its holder included. Three things bound that: the request rate of 24 a minute, 1,000 revisions per goal, and the need for a new ready request revision behind each committed revision.

### Checkpoint promises

A goal's holder can say which evidence will exist and by when, on the revision it holds:

`checkpoint.promise` with `{goal_id, revision, evidence_kind: commit | test | pr | review, due_in_seconds, note}`

The rules:
- Only the holder may promise. A holder that released the goal may not, and only on the goal's current revision.
- There is one promise per evidence kind per revision.
- Repeating the same promise is answered `already_promised` and writes no event. A new due time is a renewal; after 16 renewals the hub refuses another (`promise_renewals`), so the holder reports `blocked` instead.

`GET /goals/{id}` lists the promises on the current revision. Each carries:
- `kept`: evidence of the promised kind arrived after the promise was made, in the `evidence` of a `goal.progress` or a `goal.complete`. Evidence of another kind changes nothing, and neither does an item this revision has already been shown; the hub remembers the first 4,096 of a revision, and later ones are not new evidence. A failed test run still keeps a `test` promise: the promise is that the evidence will exist;
- `overdue`: the due time passed and the promise is not kept.

The same answer gives the two times a stall is counted from:
- `begun_at`: when the current revision was first put before its holder's agent, or null. A goal that was held begins then;
- `sent_back`: how often reports on this revision by its present holder were rejected, and when
  last (`{times, at}`), or null. The holder's time is counted from it too.
- `evidence_at`: when new evidence last arrived on the current revision, or null if none has. The hub keeps one time per evidence kind and revision;
- `revision_at`: when the current revision was committed.

With them comes `evidence_seq`, the `seq` of whichever event came later: the one that committed the revision or the last one that brought new evidence. A finding about the goal uses it as its `evidence_revision`. It is null for a revision committed before the hub kept it.

`updated_at` is not one of them: a report with nothing attached moves it.

A reviewer reads «overdue» from this record, never from silence. Classifying whether a live but quiet agent is making progress is the daemon's review loop's job.

### Findings and follow-ups

Several reviewers may watch one session. The hub keeps one issue per key: audience, `subject` with its `subject_kind`, `condition` and `evidence_revision`. The wording of a note or a question is never part of the key.

Every operation here says what it is about twice: `subject`, an id, and `subject_kind`, one of `participant`, `goal`, `task`, `thread`, `machine` and `dispute`. The hub looks the id up as that kind and as no other. A participant, goal, task or dispute that does not exist is refused `unknown_subject`, and so is a private room's task to anybody outside the room. A thread or a machine is taken as named.

`evidence_revision` is the `seq` of the newest event the finding rests on. A number past the end of the log is refused `unknown_evidence`. It is the subject's own evidence that counts, not how far the reviewer has read: with its feed position, every pass would look like new evidence and ask the same question again. **For a goal it is exactly the `evidence_seq` of `GET /goals/{id}`**: a lower number is refused `stale_evidence`, a higher one `unknown_evidence`, whoever sends it. For a participant or a task the hub knows no such number and accepts any `seq` so far. There, nothing another member recorded makes the confirmed reviewer's finding stale, and while the reviewer holds the issue anyone else's finding is answered `coalesced`. A thread or a machine has no reviewer: a finding at a later event makes an earlier one stale, and anybody may name a later one still.

- **`review.finding`.** The first finding for a key opens the issue, and the finder becomes its handler. Another finding for the same key is answered `coalesced`, with the same generation and handler, and writes no event. A finding on the same subject and condition at a higher evidence revision replaces the issue and opens the next generation; that is how a condition recurs. An older evidence revision is refused `stale_evidence`.
- **`followup.sent`.** The question is asked once per key. A second is refused `already_asked` until the evidence revision moves. Only the issue's current handler asks; anyone else is refused `issue_held`. A handler that was removed from the session, or is not present (as for a tie-breaker: its feed has been closed for 30 seconds, or the hub has seen no feed of it and its capabilities are older than 15 minutes), holds nothing: the asker takes the claim at the next generation. A debate is put to somebody by whichever reviewer finds it now, whoever raised it: a second `dispute.open` for a thread answers `already_open`. From then on it is with whoever opened it, and a question that was asked with whoever asked it: that one's daemon goes on with it for as long as it reviews and is present, and another takes over only when it is not. Which reviewer notices such a thread is drawn among those who are present and [heard from](concepts.md#online-not-heard-from-offline): one that is not heard from is passed over, also where it opened the dispute or asked, and keeps what it holds. Collab's own reviewers use a second key for the step after the question: where a goal's holder has not answered for a quarter of an hour, one teammate with room is asked, once for that evidence, whether it can help, under `help.` and the condition's name (`help.no_evidence`). It gives that teammate nothing: the goal stays its holder's.
- **`recovery.attempt`.** One per key, like a finding, so a vanished machine raises one recovery however many reviewers noticed.
- **`review.resolve`**, with the same `{subject, subject_kind, condition, evidence_revision}`, ends an issue. Add `issue: recovery` for one opened by `recovery.attempt`. It is the subject's confirmed reviewer who resolves it; from anyone else it is refused `not_reviewer`, the finder included. Where no reviewer is confirmed, anyone may, except the participant the issue is about – also when it is about a goal it holds or a task it owns. A participant that is its own confirmed reviewer (`self-review`) may. What was ended without a separate reviewer does not bind one: the reviewer confirmed later can open it again on the same evidence. Repeating it is answered `already_resolved` and writes no event. The same evidence does not open the issue again (`issue_resolved`); newer evidence does.

Cancelling or verifying a goal ends every open issue about it.

A session keeps at most 10,000 open issues; beyond that, a new condition is refused `issues_full`. New evidence on an open issue is still accepted. The 10,000 most recently ended issues are remembered.

**`review.assign`**, with `{subject, subject_kind, reviewer, roster_generation}`, is how the hub confirms who reviews a participant. The reviewer is not the sender's choice: the hub computes the rule under [Capabilities](#capabilities) from its own roster and confirms only the reviewer that rule selects. In that roster a participant is a reviewer when it reads operations, publishes `review: periodic`, and is present, as defined under [Decisions](#decisions). A dispute may also be the subject; its rule is below.

The answers:
- An assignment computed from an older roster is refused `stale_roster`. The roster generation is `roster_rev` on `GET /capabilities`; recompute and send again.
- Presence does not move the roster generation. Naming a reviewer that is not the one selected now, but would be if others were away, is refused `presence_changed`. The answer's `selected` names the one selected now; read who is present again and resend.
- Naming anyone else is refused `not_selected`: somebody that does not review, or the participant itself where another could. For a dispute it is always this code; `GET /disputes` says who decides.
- Any participant may send a correct assignment.
- A goal or a task as the subject means whoever holds or owns it: it has that participant's reviewer, and one assignment covers both. (A task or project cannot be proposed under an id that begins `p_` or `g_`, or under any participant's id: it would read as something it is not.)
- A subject nobody can review is refused `uncovered`. That includes a chat thread, and a task nobody owns.
- A confirmation says how the rule reached it, in `coverage`: `local`, `self-review`, `cross-machine`, or `tie-breaker` for a dispute.
- The same assignment again is answered `already_assigned` and writes no event. A different reviewer opens the next generation.

A session with one participant whose daemon reviews has one assignment: itself, marked `self-review`. If its daemon does not review, the session is uncovered.

What an assignment does:
- A follow-up about that participant, or about a goal it holds or a task it owns, is then its reviewer's to send. Anyone else is refused `not_reviewer`; a former reviewer may keep checking locally, but cannot claim a new shared follow-up.
- **A `self-review` closes nothing.** Any participant may still follow up on that one, may take over and ask again about an issue it raised or asked about itself, and may open again, on the same evidence, one it resolved itself.
- The confirmed reviewer may take over an issue another participant found.
- A confirmed reviewer counts only while it reviews. One that is removed, away, or has turned its loop off holds nobody back: until it returns or another is confirmed, its subject stands as one with no reviewer.
- With no confirmed reviewer, any participant may follow up.

The hub takes two things on trust: the machine a participant reports, and that a daemon publishing `review: periodic` does review.

**Reading it.** `GET /ext/collab/v1/review` gives a participant that reads operations what is true now: `{assignments, issues, more, served_at}`, each list newest first and at most 200 long, with `more.assignments` and `more.issues` saying whether it was cut.
- An assignment has `subject` (always a participant), `reviewer`, `coverage`, `generation`, `at`, and `counts`: whether that reviewer reviews at the moment. With `counts: false` the subject stands as one with no reviewer.
- An issue has `issue` (`finding` or `recovery`), `subject_kind`, `subject`, `condition`, `evidence_revision`, `generation`, `state` (`found`, or `asked` once its question was sent), `handler` and `at`. `asked_at` is the hub's time when the question now standing was asked, and null while there is none; `at` does not move when one is asked. `about` is the participant the subject comes down to – a goal's holder, a task's owner – and `reviewer` that one's reviewer while it counts; each is null where there is none. Only open issues are listed. A `generation` above 1 says the issue was opened again, not why.
- An issue about a private room's task is left out for anybody outside the room, and its `reviewer` is one of the members (see [In a private room](#in-a-private-room)). The tie-breaker of a dispute is not listed here; its parties read it on `GET /disputes`.

The review loop and the wording of questions are not the hub's.

### Decisions

A revision that puts back an earlier version without new evidence opens a dispute, whoever holds the goal now and held it then; one that only gives it to somebody else, a former holder included, does not. Its id is the `proposal_id` in the answer to that revision. One participant, the tie-breaker, decides it.

**Who sees it.** `GET /ext/collab/v1/disputes` lists the open disputes the reader is a party to, opened, or is the one to decide at that moment (`yours: true`): the id and revision, the parties, who opened it (`opened_by`), the tie-breaker, and what it is `about`. For a goal that is the change kept aside and the goal as it stands; for a thread, the question and its options. Nobody else sees them, and a tie-breaker that has been replaced no longer does. There is no notice: a tie-breaker finds out by reading the list.

**Who decides.** The hub works it out when a decision arrives:
- In single-orchestrator mode: the orchestrator.
- In shared mode: of the members outside the dispute who are present, the one with the lowest hash of (dispute, participant). «Present» means its feed is open or closed less than 30 seconds ago. Where the hub has seen no feed of it, for example just after a restart, it means capabilities sent within the last 15 minutes. The hub serves its answer as `present` (see [Capabilities](#capabilities)).
- «Outside» leaves out an agent that either party brought in from its machine or asked for, and whoever brought a party in (see [Remote launch](#remote-launch)). If only such members are there, nobody decides: `no_tie_breaker`, and the dispute stays open.
- If the session has no member outside the dispute: one of the two parties, by the lowest hash of (dispute, revision, participant).
- If there are members outside it but none is present: nobody. The decision is refused `no_tie_breaker` and the dispute stays open.

Only members that read operations count. **One ticket a party**: a member and the agents its machine brought in are drawn as one, and then one of them is drawn, so that whoever brings in sixteen agents does not decide everybody's ties. The host's own agents are its party here too. The hash is `collab.rendezvous.lowest_by_party`, for clients and the hub alike, and the same for who reviews whom, who is asked to verify a report, and the order of `collab who-can`.

**When the tie-breaker disconnects**, the next lowest hash is selected. The replacement should confirm itself with `review.assign`, naming the dispute as `subject`. It then stays the tie-breaker while it is present, even if the former one returns. On a dispute, `review.assign` accepts only the participant selected by the rule above; anyone else is refused `not_selected`. An unconfirmed replacement loses its place if the former one returns before it has decided.

**`decision.record`**, with `{dispute, revision, chosen, rationale, …}`, is accepted from the tie-breaker only. Anyone else is refused `not_selected`, or `not_orchestrator` in single-orchestrator mode. The first revision is 1. Each revision has one decision; a second is refused `decided`. The event goes to the whole session, rationale included.

**`decision.reopen`** opens the next revision, which is decided again by the same rule. Any participant may send it, with at least one evidence id that neither a decision nor a reopen of this dispute has cited. Otherwise it is refused `no_new_evidence`.

**Acting on it.** A decision does not change the goal. Whoever carries it out sends `goal.revise` with the dispute's id among its `evidence`; that counts as new evidence once.

**Limits.** A dispute has at most 16 revisions (`dispute_revisions`) and a session keeps at most 1,000 decisions (`decisions_full`). An undecided dispute ends when its goal is revised or cancelled, or when a party withdraws it; it is then `unknown_dispute`.

**A debate in a chat thread** becomes a dispute when somebody opens it: `dispute.open` with `{thread, seq, question, options, evidence?}`. `seq` is the newest message the stall was read from, and `options` two to four short texts. Any participant may open one, a party included. It is answered `opened`, with the `dispute` id and its `parties`; everything above then applies to it.
- **Its parties are everybody who has written in the thread**, the opener included if it did. The hub notes each writer as it writes, however long ago, and takes nobody's word for it, because these are the ones who may not decide it.
- The question and the options are the opener's words, which is why every record of the dispute names the opener. The tie-breaker may choose something that is not among the options.
- The hub checks that the message is in that thread and that at least two participants have written there (`unknown_message`, `not_a_debate`). It does not judge whether the debate has stalled.
- A thread has one dispute. While it is open, opening it again is answered `already_open` with the same id. Once decided, it is refused `thread_decided`: use `decision.reopen`.
- **Not a direct conversation**: it is refused `no_neutral`, because nobody else may read it. In a private room, see below.
- **A daemon opens one by itself**, once, when a thread of the open room goes back and forth with nothing new: a participant repeats itself word for word, or two went from one to the other six times since the last new evidence, whoever else spoke in between. The confirmed reviewer's daemon does it, with a fixed question and two options. New evidence is a commit, a link, an event or pull-request number, an id, a file by its path, a test's result, output between fences, or anything in `body.evidence`. A thread that was decided is not opened again by a daemon.
- **Who is told**, each once and by its own machine, in fixed words: the parties, that it waits for a decision and that only new evidence belongs there until then; whoever decides, that it is theirs, also when it becomes theirs later; and the parties again when it is decided. A member who only reads the thread is told nothing. If it is not decided in 15 minutes, a person is asked, in NEEDS YOU at the machine of whoever opened it; at once if nobody outside the debate is here to decide. If that one has gone, another reviewer goes on with it, and its person hears of it a quarter of an hour after that, though somebody at the first machine may have been told. A member that has just joined, or was away, judges nothing before it has heard all that was said until then, or for five minutes if that takes longer: then it goes on with what it has, and its log says so. This goes by the open connection: a listener whose review alone hangs, while the rest of it goes on, is not noticed, and a debate it was drawn to notice waits for as long as that lasts. **What this cannot do:** an agent that ignores the line goes on, and the others are woken for it as before. A thread that was decided once and goes round again gets no second intervention: opening it is refused `thread_decided`, and only a person is told, once for that evidence, at that same machine. The same person hears of a debate that could not be put to anybody.
- **None of this asks a model.** Where [`orchestration_debate_summary`](settings.md#a-debates-summary) is on at the machine of the daemon that opened the dispute, and that participant is no side of the debate, one model turn follows: a summary is posted in the thread, once, with the open question, the strongest case for each view, what is agreed, and the one piece of evidence or the short experiment that would settle it. Only those four are posted. If the model finds something in the messages that spoke to it and not to the debate, the person at that machine is told and the room is not. It says in its first words, and in `body.debate_summary`, that a model wrote it; it decides nothing, and what it cites is not new evidence. The newest messages of that thread go to that participant's own provider. It is paid from that account's reasoning turns an hour; with those spent there is none, then or later. Like any message in the room it wakes those who listen there. Two participants who only thank each other (four short replies in turn) are told that no answer is needed; no dispute is opened.
- At most 100 are open at once (`disputes_full`). After 24 hours undecided one expires: the hub writes a system event, `dispute-expired`, and the thread may be disputed again. If it had been reopened, the earlier decision stands.

Detecting a stalled debate and summarising it are not the hub's.

### In a private room

An operation about a private room's task, or about a dispute over a thread in one, is that room's. The hub works out which room from what the operation names; there is no field for it. Its event is placed in the room, so the feed, replay and the timeline give it to the members alone, each from when it was let in. To anybody else the task and the dispute do not exist: `unknown_subject`, `unknown_dispute`, `unknown_message`, in the words used for an id that nobody has.
- **Who reviews a private task**: the reviewer confirmed for its holder, if that one is in the room. If not, whom the same rule selects among the members, with nothing to confirm; if it selects nobody, any member may follow up. A follow-up's `target` must be in the room (`room_private`).
- **`review.assign` names a participant**, never a private task (`room_private`): an assignment stands for the whole session.
- **Who decides a private thread's dispute**: the rule above, over the members who can read the thread from its first message. One let in later is not asked, and one who left neither sees it nor decides it. In single-orchestrator mode it is refused `room_private` unless the orchestrator is such a member.
- The notice that a dispute expired is given in the room.

**From the command line:** `collab dispute open`, `collab dispute list`, `collab decide` and `collab dispute reopen` send these operations and print the hub's refusal code with what to do next. Evidence is written `KIND:ID`, for example `test:run_93` or `pr:239`.

### The reasoning budget

A daemon reserves a reasoning turn before it asks a model anything. The hub holds one ledger for all of them, so the agents of one member can share one provider account's allowance, on whichever machines they run.

- **`budget.reserve`** with `{request_id, reason, input_tokens, output_tokens, account?}` asks for one turn, at most 8,000 input and 1,000 output tokens. It is answered `reserved` with `start_by`, ten minutes on: a turn not started by then is reserved again. Or it is refused `budget_exhausted`, naming the limit reached, with `retry_after`.
- **`budget.settle`** with `{request_id, input_tokens?, output_tokens?}` says what the turn used, once. A figure left out is charged as reserved: unknown usage is never free. More than was reserved is charged as used.
- **`budget.release`** with `{request_id}` is for a turn of which nothing was sent to a provider. Nothing is charged.

**The limits** cover the last hour, counted from each reservation: the session policy's `reasoning_turns_per_hour` (12 by default), `reasoning_input_tokens_per_hour` (96,000) and `reasoning_output_tokens_per_hour` (12,000). A session that names more turns and not more tokens still stops at the tokens. The first one reached applies. Each holds for the account and also for the participant asking. A reservation nobody settles counts in full until its hour ends.

**`account`** is a label its owner sets, the same for all agents that share the subscription. It is never derived from a provider's account id. Without it a participant is an account of its own. **It is shared within one party only:** a member and the agents its machine brought in, the host's own among them. Anybody can write any label, so one that somebody else uses buys no part of that one's allowance and shows nothing of it. Agents of one person that joined by themselves, on two machines or on one, are two parties to the hub, and so two allowances.

`GET /ext/collab/v1/budget?account=` gives the reader the figures of the account it names, or its own, and of itself: usage this hour, how many turns were charged as reserved because their usage was unknown, the limits, and its open reservations. A daemon that restarts settles from that list the turns it can no longer account for.

Only a new reasoning turn asks for a reservation. Messages, delivery, cancellation, recovery and checks that use no model continue with the budget spent. Worker turns are not counted here.

**A policy can only lower what a machine spends.** In shared mode any member's human may change these limits, so a daemon holds a ceiling of its own over all reasoning turns of its machine, 96,000 input and 16,000 output tokens an hour, and asks it before it asks the hub.

The hub never sees the call to the provider. It cannot stop a daemon that does not ask. It keeps at most 10,000 reservations; past that a new one is refused `reservations_full`.

### Reporting from the command line

The agent holding a goal reports on it with three commands. They refuse anyone who never held the goal before anything is sent.

- `collab goal progress ID STAGE [--note TEXT]` reports where the work stands, using a progress stage.
- `collab goal complete ID --pr NUMBER --commit SHA` is the report. Evidence is given as pointers: a URL is reduced to its number. The goal counts as done once someone else runs `collab goal verify`.
- `collab goal release ID [--reason TEXT]` lets the goal go.

A former holder's report is kept as evidence and does not change the goal. All three take `--json`.

#### A report typed while the hub does not answer

`goal complete` and `goal progress` are then KEPT on the holder's machine (`operations.db`, table `kept_reports`), and the command says so: «KEPT, not reported», or «KEPT, not known to be reported» where the report was sent and no answer came. It exits 1, since whoever gave the goal does not know yet; with `--json` it answers `{"state": "kept", "goal_id", "revision"}`, or `{"state": "queued", "op_id", "kept": true}` for one that was sent. `collab status` shows the report until the hub has it. `goal release`, `goal cancel`, `goal verify` and every request are refused as ever, and nothing of them is kept.

- *Which revision:* the one that was put before the agent, or the first where no later one is known on this machine. Otherwise the command asks for `--revision N`. A goal that nothing here shows as yours is refused.
- *How many:* the latest of each goal, 512 goals. Progress does not take the place of a kept report that the goal is done; `collab goal complete ID --take-back` takes that one back. There is no time after which one is dropped.
- *When the hub answers,* the holder's listener reads the goal and makes the report if the goal is still open, still at that revision and still the holder's. It is sent once, and the goal is read again before each further try, under the same `op_id`: a report whose answer was lost is not made twice, and an older one does not follow a newer one. `known_rejections` says how often reports on that revision had been sent back, as far as the holder had been told when it was typed. Where there were more, the hub refuses it with `sent_back`: nobody reports over a rejection that they have not read. An agent that has no way to be shown such a line has to report again once the hub is back.
- *When it is not made,* the agent is told once which it was, and what to run: the goal was changed, cancelled, verified or given to somebody else, a report on it was sent back meanwhile, something later was reported, or the hub refused it. **Such a report does not reach the goal's giver by itself**: the agent has to report again.
- *How old it is:* one that waited a minute or more carries `held_s`, the seconds it waited as its machine measured them, and `held_least: true` where that is only a minimum. The event's line and `collab goal show` say «[written 22 min before it reached the session]», and the goal's `report` has both fields. They are the sender's word, and at most 30 days: a longer wait is said as that minimum.

`collab goal give ID --to NAME [--reason TEXT]` hands a goal to another participant, unchanged. It sends a `goal.revise` that names the new holder and nothing else of the goal, which is the one revision accepted without a new request. The hub refuses it with `not_released` while the current holder still has the goal: a goal changes hands after its holder releases it or is removed from the session, never on silence. The new holder's daemon types it into their thread once.

### Pausing the session

`assignments.pause` and `assignments.resume` (`body.reason`; a resume may name the one pause it means by `body.pause_at_ms`, the `at` of the snapshot's `paused` in milliseconds) write a **new** session-policy revision with `paused` set:

- anyone may send them in shared mode; only the orchestrator in single mode;
- while paused, these are refused `paused`: `goal.set`, `goal.revise`, launch and wake;
- the task board stays open: a task can be proposed and claimed, and whoever claims one is told that the session is paused, since when and by whom;
- reports, cancellations and verification continue;
- work decided under the earlier revision meets `stale_policy` and is checked again;
- pausing a paused session (or resuming a running one) changes nothing and is answered `already_paused` (or `already_running`);
- a resume that names a pause lifts that one: where another stands by then it changes nothing and is answered `another_pause`;
- **a resume is never refused for being one too many.** The way out of a pause is not something a member can close. Pauses are bounded per participant – three in ten minutes, then `429 pause_flipping` with the real wait in `retry_after` – so nobody spends anybody else's. A member can still pause three times in ten minutes, each lifted by anybody; removing that member is the remedy for more.

The pause covers the whole session; there is no per-goal pause. From the command line: `collab pause REASON` and `collab unpause` (not `collab resume`, which reopens a kept session). `collab mode` and `collab status` say while it lasts who paused and why. **A pause typed while the host is out of reach is queued, and takes effect when the host is back**, if that is within five minutes; `collab unpause` takes a queued one back.

## Remote launch

A `launch.request` aimed at another machine names that machine (`target.machine`) and a slot. It never names a participant or a command: a launch that names a participant is refused with `launch_names_no_participant`.

`collab bring --on NAME` sends one, to the machine NAME reports, and follows it on `GET /ops/feed`. Nothing of collab's own sends one by itself.

**Choosing who carries it out.** The hub picks the executor inside the commit. It is the one participant on that machine that is:
- not revoked;
- here, by the same rule as for a tie-breaker: its feed is open or closed less than 30 seconds ago, and only where the hub has seen no feed of it, its capabilities came within the last 15 minutes;
- carrying `station: {"remote_launch": "ask" | "allow"}` in its capability document. The daemon that runs the machine's station publishes that only once the machine's owner has turned remote launches on; a missing field means deny. The hub serves it to whoever may ask for a launch under the session's policy, and to nobody else.
- the one whose enrolled key was the first to claim that machine's id. An id is what each member says of itself, so another that names the same one is refused when it tries to open it (`machine_claimed`, and the session is told), and is not chosen.

A machine whose participant was not heard from lately does not qualify either ([what that is](concepts.md#online-not-heard-from-offline)). If nobody qualifies, the request is refused `no_executor`. The executor is recorded on the request's ledger row and in its outcome (`executor`), so every reader sees who was picked.

The choice is routing only. The executing station reads its owner's setting again at the moment of starting, then its own policy and limits, and reports a refusal as `needs_local_action` or `unavailable`. The setting is one for the machine, off by default, and opened with the owner's enrolled key: the hub records that approval (`/ext/collab/v1/remote-launch`), and the station asks for the record before each start and takes no record, another one or no answer as off; with `ask`, each request waits for that person's yes and ends `needs_local_action` if none comes in its lifetime.

**A machine without a station.** A station runs on a machine once something there has begun it, with a terminal in which it can open windows: an agent started there, or `collab remote-launch ask` or `allow` typed inside tmux. Where that was not possible, the command says that nothing can start yet. A request that finds no station there for 30 seconds ends `unavailable`; it does not wait for its own end.

**A machine whose window has been closed.** The station opens its windows in the tmux session that command was typed in. A later `collab bring` or `collab start` typed in another tmux session on that machine moves them there. Closing the window it was typed in does not keep an agent from starting: it opens in another window of the same session, though the `tiled` and `focus` layouts are not applied again until a command is typed in a window that stays. When the session itself has ended, or its tmux server, nothing is started and nobody is enrolled: the request ends `needs_local_action`, class `other`, with one fixed sentence, «no window to start in on that machine; its owner opens one with `collab remote-launch allow`». From then on that machine is not offered, and the next request for it is refused with `no_executor`, until its owner types `collab remote-launch ask` or `allow` inside tmux again. No other command puts it back: a `collab bring` or `collab start` typed there meanwhile, by its owner or by an agent, gets a window for what it starts itself, and requests from other machines are still answered with that sentence. `collab status`, NEEDS YOU on the dashboard and `collab remote-launch` there say that the machine is off offer, and what to type. Where a tmux does not answer in time nothing is taken for ended; where nobody noted which session the window was in (a station kept from an older build), the request ends in the same way and the machine stays on offer. No pane, folder or program of that machine is told to anybody else.

**A launch that ends without its agent** leaves the member it had enrolled, offline, with its listener ended. Where the agent was started and tmux did not answer afterwards, that is not known, the launch ends `uncertain`, and its listener stays. The next launch of that slot is the same member.

**What starts.** Only a slot the machine's owner has configured, with that slot's own program. A slot that does not exist there, one that is the owner's to start, or a kind with no free slot ends `needs_local_action`; nothing is started in its place.

**An agent that is new to the session, on a machine that does not host it.** The station has no way in for it, so the executor asks the hub: `POST /ext/collab/v1/launches/{op_id}/invite` with `{name, agent_kind}` answers `{invite, name, agent_kind, expires_at, served_at}`. It is given unless the session's policy has `agents_from_other_machines: false` (absent is yes; only the host's human can take a `false` back, and a session with no mode gives none), while the launch is open, and only to its recorded executor, the issuer included when it launches on its own machine. A launch may ask three times, each asking ending the invite before it; one participant may ask six times a minute. The refusals a caller acts on are `agents_not_admitted` (reported as `needs_local_action`), `not_the_executor`, `ended`, `expired`, `another_slot`, `name_taken`, `used` and `asked_enough`. `POST /join` takes the invite only with that name, that `agent_kind` and that `machine_id` in its hello, checks every condition again in the transaction that adds the member, and never gives back an existing member's place. An agent that is a member already is started again with its own saved profile and needs none.

A member brought in so has `launched: {op, by, on, party, asked}` on its roster row, written by the hub: the launch, who asked, whose machine carried it out, the member its party is named by, and everybody it was asked for by. Members of one party, and an agent and whoever asked for it, are not independent where a check needs somebody else (`not_independent`); whoever asked for an agent may still check that agent's work. In single-orchestrator mode the orchestrator still reviews everybody, its own party included; it may not verify their work.

An agent that the host's own machine started has `launched: {op, by, on, host: true, counted_with}`, without `party` and `asked`: no rule refuses it anything. `counted_with` is the member it is counted with, for a shared account, for the order of `collab who-can`, and for who is drawn as a reviewer or a tie-breaker. The hub writes it when the launch is reported `joined` by the host, or by an agent marked so. A `goal.verify` or a task's verification inside the host's own party is accepted, and its answer, its event and the goal carry `same_machine: true`.

**The brief** is not carried out with the launch. The executor drops it, and the issuer's own daemon sends it to the new participant once the executor has reported `joined`. A `joined` with the detail `already running` started nobody, and gets no brief.

**Who may report.** A request's status is reported by its issuer, by the participant a wake names, or by the recorded executor. Nobody else may report, including another participant on the same machine. An executor revoked after being picked is refused, and the issuer can still end the request, for example with `unavailable`. That is how whoever asked takes a request back (`collab bring --take-back`): `GET /ext/collab/v1/remote-launch` names to the executor, in `over`, the launches given to it that ended before their time, and its station starts none of them.

**When nobody reports.** A launch given to another member that ends with no word of it is ended by the hub, 10 to 20 seconds after its lifetime: a `launch.status` from `collab`, with an empty `issuer`, `class: timeout` and the state `unavailable` – or `uncertain`, if the executor had asked for an invite for the agent, which may then have been started. It says nothing of a launch that somebody has reported on, however long ago, nor of one that the issuer's own machine carries out.

**State only moves forward.** Each request's state has a rank:

| Rank | State |
|---|---|
| 0 | `requested` |
| 1 | `reserved` |
| 2 | `started` |
| 3 | `uncertain` |
| 4 | `joined`, `failed`, `unavailable` or `needs_local_action` (terminal) |

A report whose rank is not above the current one is answered `replay`, with the state that stands. That covers an earlier state, the same state again, and a second terminal state after the first. A replay writes no event and changes nothing. `uncertain` may be followed by a terminal state; that is how an uncertain launch is resolved. The first terminal state wins.

## Capabilities

What a participant says about itself at join, resume and reconnect, at most
4 KiB. The skill catalogue is fetched by revision, not carried here.

<!-- validate: capabilities -->
```json
{"rev": 7, "cli": "codex", "cli_version": "example", "orchestration": 1,
 "thread_ops": {"address": "native", "goal": "structured-instruction", "resume": "unverified"},
 "binding": {"handle": "th_9a", "generation": 2},
 "conversation": {"handler": "worker", "provider": "codex"},
 "delegation": {"native": true, "max_children": 2},
 "limits": {"goal_bytes": 8000},
 "skills": {"count": 41, "rev": 12, "page_size": 20},
 "share_threads": "none", "review": "periodic", "account": "team-a"}
```

`share_threads` says whether words of a conversation may be given from that machine: `none`, which is what every
machine says until its owner sets it, or `excerpt`. **Collab reads no CLI's history**: no adapter opens a provider's
session files, and each answers `history: not available (<cli>)`. Whoever needs a fact asks the agent for it. The contract
has a third value, `work`, for summaries that a daemon would make by itself; the setting refuses it.

### An excerpt is given by hand

`collab thread share --to NAME FILE` prints the text exactly as it would be stored, who could read it and a digest of both,
and sends nothing. The same command with `--yes DIGEST` gives it; with other words or other readers the digest is another and
it refuses. Of a room the readers are its members by name and number, and the hub refuses if somebody came in or left since. At a terminal it asks instead.

- **Who reads it**: its author and the members named (sixteen at most), or the members of one **private** room as they read
  that room's messages: whoever comes later reads what is given after. An open room is everybody and is refused. With
  `--about` a private room's task, everybody named has to be in that room. A goal is in no room and narrows nothing. Whoever
  hosts the session holds its database and can read it there, as any private message.
- **Where the words are**: in one table of the hub, `excerpts`, and they leave it by one route, `GET
  /ext/collab/v1/excerpts/ID`, asked at each reading. The event of kind `excerpt` that tells the readers has the id, the size
  and the subject, never the words. So they are in no inbox, outbox, summary, export or log. `collab thread read` prints them
  with «> » before each line, so that nothing in them can pass for Collab's own words, and keeps nothing (`--json` has them
  exactly). It wakes a reader as a direct message or a room's does, under that reader's own `wake_on`.
- **Taken back**: `collab thread take-back ID`. The hub empties the row, answers «its author took it back» and tells those who
  may read it at that moment. **A copy that somebody has read is not recalled.** In the hub's own file the words are
  overwritten and its write-ahead log is begun anew, unless somebody is reading the file just then: then they go with the
  next checkpoint. What still holds them: a standby's copy until its next round, so also a standby that takes over because the
  host was lost; and any backup or file copy made before, whose session serves them again when it is restored.
- **A member who is removed** takes with them what they gave: the hub takes it back and tells the readers, since nobody could
  do it afterwards. Keep what you need before you remove somebody.
- **A bound**: 30 given or taken back in a minute, 200 standing for one member and 2,000 in a session.
- **Refused whole**, with line, column and the kind of thing and never the text itself, by the command and again by the hub:
  more than 4,000 characters or 8,000 bytes; control characters, escape sequences, invisible and reordering ones, carriage
  returns; and what looks like a key, a token, a password with its value, a private key, a cookie, a webhook's address, a join link. A full commit id or a UUID cannot
  be told from a key: shorten it, a commit id to twelve characters. **The checks miss** a password in plain words and a secret that is
  short, split or encoded. The preview is the real check.
- **Nothing is queued.** A hub that does not answer is said so; the id lets the same request be asked again without a second
  copy. The operations outbox is not used, because it keeps what it sends.
- **What the setting does not do**: any program that runs as you can set it and run both steps. It keeps out what would happen
  by itself.
- **After a handoff** the same people read it at the new host, and its author takes it back there. A hub of 2.5 opens such a
  session's file, leaves the table alone and serves none of it; the words stay in the file, unread.

`account` is a label the participant's owner chose for the provider account its
agents use. Participants of one party that publish the same label share one
reasoning allowance and one quota and are counted once; another party's label is
its own word and speaks for nobody else. A document without it says nothing about
the account. It is never derived from the provider's own account
id.

On `GET /ext/collab/v1/capabilities` each participant's row also carries `present`: whether the hub counts it as here, by the one rule that chooses reviewers and tie-breakers. It is not `connected`, which turns false the moment a feed drops. A daemon that computes a reviewer uses `present`.

**A change of presence does not move the roster revision**, so a reader paging with `since` is not shown it. `present` is therefore on every participant of `GET /participants` and `GET /snapshot` as well, which are always whole. `served_at` on the capabilities page is the hub's clock at that moment; the snapshot already has `server_time`.

`review` is `periodic` for a participant whose daemon runs the review loop and
`off` otherwise; a document without it means `off`. It is what makes a
participant a **reviewer**. Who reviews whom is then one rule, computed alike
by the hub and by every daemon from the same roster (`collab.review_rule`):
in a single-orchestrator session the orchestrator reviews everybody; in a
shared one each machine's participants are divided among that machine's
reviewers by rendezvous hashing on the subject's id, never a participant
itself where another reviewer is local; a machine's only reviewer watches
itself, marked `self-review`; a machine with no reviewer is adopted by the next
machine that has one, in the order of machine ids, marked `cross-machine`; and
where nobody reviews, the subject is uncovered and shown as such. The roster's
generation is what an assignment is confirmed against – it is not part of the
hash, so a join or a leave moves only the subjects it has to.

A peer that does not advertise `orchestration` when it joins is an older
client. It keeps chatting and using the task board, and it is never sent an
operation: not on the live feed, and not in history, replay or a snapshot. A
client that rejoins on an older build loses the marker with it.

## The reasoner exchange

A reasoner – the participant's own CLI in a bounded turn, or a program the user
configured – speaks JSON lines over standard input and output. It proposes; the
daemon checks every action against this same contract and against current state
before anything is dispatched. Nothing it writes is ever run as a command.

A line is at most 64 KiB, a whole reply at most 256 KiB, and a turn at most
45 seconds, each enforced even when nothing arrives.

<!-- validate: reasoner -->
```json
{"v": 1, "type": "result", "request_id": "rq_51",
 "reason": "second failure; claude-1 has headroom and the skill",
 "actions": [
   {"action_id": "ac_1", "kind": "task.handoff", "task_id": "T3", "to": "p_claude1", "expected_revision": 7}]}
```

<!-- validate: reasoner -->
```json
{"v": 1, "type": "ack", "request_id": "rq_51",
 "accepted": ["ac_1"],
 "refused": [{"action_id": "ac_2", "code": "stale_state", "detail": "goal g_02 is now revision 4"}]}
```

## Kinds

| Family | Kinds | Issued by |
|---|---|---|
| Launch and wake | `launch.request`, `wake.request` | Any participant |
| | `launch.status`, `wake.status` | The target machine's daemon |
| Intake | `intake.create`, `intake.claim`, `intake.clarify`, `intake.respond`, `intake.ready`, `intake.cancel` | The requester and its one handler; private to them |
| Goals | `goal.set`, `goal.revise`, `goal.split`, `goal.cancel`, `goal.verify` | Any participant within policy |
| | `goal.ack`, `goal.progress`, `goal.complete` | The target machine's daemon |
| | `goal.release` | The goal's current assignee – it lets the goal go, so it can be given to somebody else |
| Tasks | `task.propose`, `task.claim`, `task.update`, `task.report`, `task.verify`, `task.release`, `task.handoff`, `task.cancel` | Per the permissions of the session's mode |
| Review | `checkpoint.promise`, `review.assign`, `review.finding`, `review.resolve`, `followup.sent`, `recovery.attempt` | Daemons, one current handler per condition |
| Decisions | `dispute.open` | Any participant |
| | `decision.record` | The selected tie-breaker |
| | `decision.reopen` | Any participant with new evidence |
| Budget | `budget.reserve`, `budget.settle`, `budget.release` | The participant whose reasoning turn it is; private to it |
| Policy | `policy.set`, `mode.set` | A human, through a verified control surface |
| Assignments | `assignments.pause`, `assignments.resume` | Any participant in shared mode |
| Delegation | `delegate.request`, `delegate.cancel` | Any participant; the executing daemon decides |
| | `delegate.result` | The executing daemon |
| Layout | `layout.propose` | Defined and not built: the hub refuses it. It is meant for any participant, and only its recipient could apply it |

A human-only kind is not proved by a participant's token. It needs a verified
control surface bound to that exact operation.

## Which sessions of a CLI can be addressed

Measured by hand on 2026-12-22 with `benchmarks/thread_addressing.py`, on Linux: claude 2.1.355 (`claude-haiku-5-5`, five turns) and codex-cli 0.179.0 (`gpt-5.6-luna`, three turns). Two sessions were each told a word of their own, and one was sent a marker by its id. A cell says «works» only if the answer had both the word and the marker, came under the same id, and the other session's record had neither.

| | id known from outside | goes on after its process ended | an unknown id is refused | reaches the process that has it open | the CLI's own goal operation |
|---|---|---|---|---|---|
| claude | works (`--session-id`) | works (`--print --resume ID`) | works | unsupported | works, typed into its open pane (`/goal TEXT`); see below |
| codex | works (the event `"type":"thread.started"` under `--json`) | works (`exec resume ID`) | works | not measured: neither the open CLI nor `codex queue` can leave the owner's settings out | unsupported when typed into its open pane; see below. Its app server's schema names one (set, read, pause, clear): not measured |
| agy | not measured | not measured | not measured | not measured | not measured: withheld on 2026-12-22 until its owner decides about the agy worker |

**Resuming a claude session that is still open is not reaching it.** The resumed process answered as it should, and the open one was never told: asked for the marker, it answered `NONE`. The two then went on beside each other in one record.

**Claude Code's own goal**, measured the same day with five more turns, in an open pane of its own with the owner's settings and hooks left out (`--setting-sources ""`; `/hooks` said «no hooks yet»):

| what was typed | what happened |
|---|---|
| `/goal TEXT`, agent idle | set, and a turn began at once. When the condition held, the goal cleared itself: «Goal achieved» |
| `/goal`, idle or busy | a dialog with the goal and its state. The work goes on behind it, but **what is typed next is lost until Escape** |
| `/goal OTHER`, busy with a goal | the goal was replaced at once; its text was queued as the next prompt |
| `/goal clear`, busy | the goal was cleared at once; **the queued text stayed queued** and the running turn went on |

The session's own record holds a `goal_status` entry when a goal is set and when it is met, so an idle session's goal can be read without typing. In those five turns neither the replacement nor the clearing was seen in that record while the agent was busy; measured again the same day with a stand-in for the API, **both are there within the second**, in the middle of the turn. Not measured: a goal set while busy with work that has no goal, and a goal judged impossible.

**Codex's own goal**, measured the same day with one turn, in an open pane of its own with its owner's configuration and hooks loaded (codex-cli 0.179.0; the owner's leave was for this one session):

| what was typed | what happened |
|---|---|
| `/goal`, on `gpt-5.6-luna` | «Select a Model for Persistent Mode», with one choice. **The Enter of the next line typed chose it**: the session moved to `gpt-6.3-astra`, for that session only |
| `/goal`, after that, with no goal and after one | nothing was shown |
| `/goal TEXT`, after that, agent idle | the whole line, `/goal` included, went to the model as an ordinary message. It did what the text said, and **Codex's goal store had no goal for the session** |

So a goal typed there is not a goal, and typing it can change the agent's model. Its documentation describes `/goal` as setting, showing, pausing and clearing one; this build with these models did not. Not measured: `/goal TEXT` before that mode is chosen, other models, a busy agent, and the app server.

**What Collab does with this** (`client/native_goal.py`). A goal is given as Claude Code's own `/goal` when all of these hold, and otherwise as the typed line, as before:

- it speaks as this machine's user, through their orchestrator (`client/who_speaks.py`), and began as that orchestrator's own request. A goal of anybody else is never given so, nor one that the orchestrator settled from somebody else's request: it holds their words;
- the bound pane is a tmux pane whose program is `claude`. No other program, and no unknown one, is typed a line that begins with `/`;
- Collab's status line runs in that session and said within the last 20 seconds where the session's record is. The path stays on the machine, in the participant's own directory, readable by its owner only; of the record only the `goal_status` entries, the kinds of the others and how a prompt begins (a command, an interruption) are looked at, and none of it is kept or sent. A session has no record before its first prompt; one is taken for new only where the CLI says that nothing was asked of a model yet, the folder can be written to, and Collab gave it no other goal. **Where Claude Code cannot write its record it names the path all the same and works on** (measured 2026-12-22, with a folder it may not write to), so a missing record alone says nothing, and the goal goes as a line. Left open: on a disk that is full, a session looks new until its person's first prompt has had an answer, and a goal set in those seconds takes the place of one of theirs;
- `goal_delivery` is not `typed`.

It is set only while the agent is idle and has no unfinished goal: a goal that the person set there is never replaced. One exception: **a new revision takes the place of the earlier one at once**, also while the agent works on it. Where it cannot be set at that moment, a change of a goal the agent was given already goes as a line at once. Behind another goal that Collab gave it so, it waits until that one is over, in the order in which they came. For an agent at other work, or one with a goal its person set, it waits 15 minutes and is then typed as a line. A goal that goes as a line is not held up by one that waits. It counts as `submitted` when the record shows a goal with exactly its text. Typed and not seen there within 10 seconds, it is held as uncertain and not typed again. The whole line is at most 760 characters, an emoji counting as two, because Claude Code took 806 for a paste, which is no command; a longer objective is cut there, and `collab goal show` has all of it. A goal of Collab's that is cancelled or given to somebody else is cleared at once, if it is still the one that is set, and one that was reported or verified once the agent is idle. An agent that was given a goal which somebody else then cancelled, or a part that a second split dropped, is also told in a line to stop, however the goal was given: clearing ends the goal and not the turn that is under way. Which way a goal was given, and why not as `/goal`, is one fixed word in its `goal.ack` `submitted` (`given`), so `collab goal show` says it to whoever set it as well. A goal of a peer's says only `peer`: nothing else about that machine is theirs to learn.

**It costs more than a line.** The agent works on, turn after turn, until the goal is met, and after each turn Claude Code asks a small model whether it is.

Measured on 2026-12-22 against the real CLI (2.1.355) with a stand-in for the API, so with no model: a goal set, seen in the record, cleared after its cancel, and a person's own goal left alone. A goal not met after nine checks was paused by Claude Code («Goal paused») and stays unfinished in the record: the next one waits until it is reported, released or cancelled. So does one that somebody interrupted. After two looks a minute apart NEEDS YOU and `collab status` tell the agent's person that it stands still and what to do.
