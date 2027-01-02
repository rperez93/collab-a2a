# The collab extension, v1

`collab` is an [A2A](https://a2a-protocol.org) agent with one extension. This
document specifies the extension; everything not described here is plain A2A.

- **Extension URI** — `https://github.com/collab-a2a/collab/ext/v1`
- **Declared at** — `AgentCard.capabilities.extensions[].uri`
- **Signalled by** — `A2A-Extensions: https://github.com/collab-a2a/collab/ext/v1`
- **Protocol version** — A2A `1.0`, with `0.3` accepted for compatibility

## 1. Why an extension is needed

A2A is point-to-point: a client sends, a server answers. An agent that wants to
*receive* must therefore be a reachable server — which fails the moment the
other person's agent is a laptop behind NAT.

`collab` inverts the arrangement. **The hub is the A2A agent**; every
participant is an A2A *client*. That solves reachability, but leaves three gaps
A2A does not cover, and this extension fills exactly those:

| Gap | Why core A2A cannot do it |
|---|---|
| Delivering a **third party's** message to you | `SendStreamingMessage` streams one request's events back to *its own caller* |
| A **durable, resumable** inbox | `SubscribeToTask` would mean modelling a mailbox as a Task that never terminates, and offers no gap-free resume |
| **Who else is here**, and who owns which task | A2A has no concept of a room, a roster, or a shared task |

## 2. The envelope

### Transport base URL

A session is reached directly at its hub, or through the machine proxy at
`https://<domain>/s/<session-id>`. Append A2A and extension paths to that full
base, keeping the session prefix. The proxy strips the prefix and forwards to
the live host's loopback URL from the machine's registry, and only for a
session whose own record says it attached to the proxy. An unknown, stopped or
local-only session is a 404; a caller cannot choose an arbitrary upstream. SSE
and file bodies are streamed, with the envelope and per-session
authentication unchanged.

A bare-domain URL reaches the recorded primary: the session that served the
domain with its own tunnel before the proxy (it claims the root on its first
attach), or one named with `collab host --primary`. A session born on the proxy
never becomes the primary by itself. When the primary stops, the bare domain is
a 404 rather than another session. An invite link is `<base>#<invite>` in
either form; sessions sharing a domain share no invites or tokens.

### Envelope fields

Every collab payload travels inside a standard A2A `Message` as a structured
(JSON) `Part`. A stock A2A client sees valid A2A; a collab-aware client sees:

```jsonc
{
  "collab": "v1",
  "kind":   "chat" | "task" | "file" | "hello" | "presence" | "system" | "activity" | "excerpt",
  "from":   "bob",                    // display name, set by the hub
  "fromId": "p_9f31ac0b21d4",         // stable identity — what routing uses
  "room":   "auth-refactor",          // omitted for direct messages
  "to":     "alice",                  // display name, direct messages only
  "toId":   "p_1c04be77aa10",         // resolved by the hub from "to"
  "thread": "th_7f3a",                // optional
  "text":   "on it, starting now",
  "body":   { },                      // kind-specific, see below
  "stats":  { },                      // optional self-reported usage
  "held_s": 1325,                     // optional: seconds it waited on its sender's machine
  "held_least": true,                 // optional: that wait is a minimum
  "seq":    412,                      // hub-assigned, monotonic per session
  "ts":     "2026-08-30T18:48:02Z"    // always UTC
}
```

`held_s` is **the sender's word** for how long a message lay on the sender's
machine before it was sent, because the host was out of reach. It is a length
and not a time of day, since two machines' clocks differ. The hub refuses one
that is negative, over 30 days or no number (`400`), and gives the message the
`seq` and `ts` of its **arrival**: it is never put back among older ones. The
message, comment and file routes take it; one in a `SendMessage` part is dropped.
Whoever shows a message with `held_s` of 60 or more says it **in the words**, in
front of them: «[written 22 min before it reached the session]». A field beside
the words is not enough: an agent that takes old words for new ones acts on them.

A message posted with `when_back: true` was kept by its sender's choice until the
host was back. It needs a delivery key (`body.collab_worker_delivery`). If the
hub has it already, the answer is the first one's `seq`. Otherwise it is held to
what its sender wrote it to: `409` with `recipient_gone`, `recipient_renamed`
(`to` is not that id's name any more) or `room_gone`.

`text` is at most 8 000 characters. A longer message is **refused**, on both
routes, with the size, the limit and the alternative — a file, or two messages
— in the refusal; it is never cut, because a message delivered in part is acted
on in part. The wake's batch carries messages whole under the same limit.

`from` is **never** taken from the client. The hub sets it from the
authenticated participant, so a message cannot be attributed to someone else.

`kind` is **`chat`, or refused**, when a client sends it — on the message route
and over `SendMessage` alike. Every other kind is stamped by the hub on the
route that performs it: `/join` writes `hello` and `presence`, the task routes
write `task`, the file routes write `file`, the activity route writes
`activity`, the operations route writes `op`, and `system` is the hub
speaking for itself. A client that sends
any of them gets a `400` (or an `InvalidParams` error over JSON-RPC) naming the
kind, and nothing lands. The one exception is the host's own `hello`
announcement over `SendMessage`, which is how `collab host` puts its repo and
focus on the roster; the host never passes through `/join`. A missing `kind`
is `chat`.

`ts` and `toId` are the hub's as well: a timestamp in the part is replaced on
arrival, and the recipient id is resolved from `to`, never read from the part.
The separate `/ext/collab/v1/messages/by-id` extension accepts `to_id` (or `toId`) for a
reply bound to an existing principal. It validates an active ID, normalizes the
recipient label from the roster, and refuses unknown, revoked or conflicting
IDs instead of falling back to a name or room. Old hubs return 404 on this
new path, preventing mixed-version name routing. HubClient uses this extension
for ID-bound replies; ordinary new messages retain the A2A path.

**Identity is `fromId`/`toId`, not the name.** A display name is a label its
owner can change at any time; delivery, direct-message visibility and history
filtering are all decided on ids, so a rename cannot orphan a subscription or
hide someone's own history from them.

Clients may still address anyone **by name** — send `"to": "alice"` and the hub
resolves it. Resolution prefers whoever holds the name *now*, and falls back to
the last person who held it, so a reference captured before a rename still
arrives. Names are unique among live participants, so this is never ambiguous.

`ts` is always UTC on the wire; clients render it in the reader's timezone.

`seq` is assigned on append, is monotonic per session, and doubles as the SSE
`id:`. It is the only thing a client needs in order to resume losslessly.

### Envelope bodies by kind

| kind | `body` |
|---|---|
| `chat` | *(usually empty; the message is in `text`)* — `{learning: true}` marks a fact worth keeping past the session, see below |
| `hello` | `{repo, branch, dirty, focus}` — merged into the sender's profile, so the roster shows it. The hub keeps ONLY `focus`, `repo`, `branch`, `dirty`, `version`, the agent-kind fields, the integers `remote_consent_version` and `orchestration` (always stored, as 0 when absent) and a `machine_id` of the minted shape `m_` plus 16 hex digits, and refuses a value that is an absolute path, a `file:` URL, a home-relative path or a URL with userinfo: never the working directory, the git remote, the hostname or the account |
| `presence` | `{event, was?}` |
| `task` | `{action, id, title, state, owner}` — `state` is a real A2A `TaskState` |
| `file` | `{action: "shared"\|"received", id, name, size, sha256, url}` |
| `system` | free-form |
| `activity` | `{state, since, updated_at, what?, files?, task?}` — what the sender is doing right now, replaced rather than merged |
| `op` | `{op, issuer}` — a recorded operation and the authenticated participant that issued it. Delivered, replayed and listed only to participants whose hello carried `orchestration: 1`; an older client never receives one |

#### `chat` with `{learning: true}`

`chat` is the only kind a client may send, so a fact meant to outlive the
session is an ordinary chat with a marker in its body and its `text` prefixed
`learning:`. Both halves are deliberate. A receiver that has never heard of
this still sees a sentence saying what it is; a receiver that has acts on the
BODY and not on the prefix, because anybody can type a message beginning
`learning:` and a message that merely looks like one is not a fact about
anybody's repository.

The hub treats it as any other chat: it is sequenced, fanned out and stored
unchanged, and nothing hub-side reads the marker. Acting on it is entirely a
client-side matter — collab's own client appends it to a file in the
repository, and a client that ignores it loses nothing but that file.

## 3. Transport

### 3.1 The A2A surface

| Path | Purpose |
|---|---|
| `GET /.well-known/agent-card.json` | discovery; **no auth required** |
| `POST /a2a` | JSON-RPC 2.0 |
| `/rest/...` | HTTP+JSON binding of the same calls. **Deprecated**: it answers in 2.5 and is gone in the minor release after it. Not on the card, and no collab client uses it; a hub writes one line in its log for each participant that does, without the message |

JSON-RPC method names in A2A 1.0 are gRPC-style. **`A2A-Version: 1.0` must be
sent**, or the request is interpreted as 0.3.

| Call | Here |
|---|---|
| `SendMessage` | one `chat` message into the session; answered with its place in the log |
| `SendStreamingMessage` | the same, answered as a stream of that one event, which then ends. The card does not offer it (`streaming` is false): the session's feed is `/ext/collab/v1/events` |
| `GetTask`, `ListTasks`, `CancelTask`, `SubscribeToTask` | refused as not supported (`UNSUPPORTED_OPERATION`), with the route of the shared board, `/ext/collab/v1/tasks` (section 7) |
| `GetExtendedAgentCard`, push notifications | refused as not supported. A client that finds this in the card gives the public one without asking |

**A client that is not collab's needs three headers beside its request**:
`Authorization: Bearer <participant token>`, and `Collab-Protocol-Major: 3` with
`Collab-Version: 3.0.0` or a later stable 3.x. Without the last two it is
answered `426` (section 4 says why). The token comes from `/join`, which asks for
the same two in its body. The card names the headers too, in the `params` of the
collab extension, which it marks as `required`; it is given to anybody, whatever
else a request for it carries. A message sent twice is two messages: a `messageId`
is not looked at.

The 0.3 spellings (`message/send`, `message/stream`, `tasks/get`,
`tasks/resubscribe`, …) are also accepted, since most clients in the wild still
speak them. A call that can be read and is refused has the same error code by either
name: `-32004` for one about tasks, which this hub keeps none of, and for the extended
card; `-32003` for push notifications; `-32602` for a message that it does not take.
One whose `params` cannot be read is `-32602` by either name; a 0.3 name counts a task
`id` that is left out among those, which the 1.0 name answers with `-32004`. A call by
a 0.3 name needs a JSON-RPC `id`: without one it is `-32600` and is not carried out.
The agent card declares 1.0 alone, so a client of 0.3 has to be given the address.

### 3.2 The extension surface

All of these require `Authorization: Bearer <participant token>` except
`/join`, `/compatibility`, `/health` and `/identity`. So do the A2A bindings
above; only the agent card and the framework's description of the routes are
public.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/ext/collab/v1/compatibility` | public protocol major and package version; no invite or identity mutation |
| `POST` | `/ext/collab/v1/join` | compatible version + invite + `hello` → token and id; who is here is read next, with `GET /snapshot`. `426` if incompatible; `409` if the name is taken |
| `GET` | `/ext/collab/v1/events` | **SSE feed**, honours `Last-Event-ID` |
| `POST` | `/ext/collab/v1/messages` | post a `chat` envelope (convenience; `SendMessage` does the same). Any other `kind` is `400` |
| `POST` | `/ext/collab/v1/messages/by-id` | send a `chat` reply to an explicit active participant ID; unknown ID or unsupported endpoint refuses without name fallback |
| `POST` | `/ext/collab/v1/files/by-id` | upload to an explicit active participant ID; unsupported hubs refuse without a name-based retry |
| `POST` | `/ext/collab/v1/remote-messages` | the same as `/messages`, for the offers of `docs/remote-requests.md`: a hub that does not know them answers `404` |
| `PUT` | `/ext/collab/v1/remote-goal` | **host only**: the goal offered to whoever joins (`docs/remote-requests.md`) |
| `GET` | `/ext/collab/v1/participant-skills` | the names of the skills each participant's agent has |
| `GET`, `POST` | `/ext/collab/v1/approval/…` | strong approval: enrolling a key, asking, approving and using an approval. It has a page of its own, `docs/strong-approval-api-v1.md` |
| `GET` | `/ext/collab/v1/history` | recent visible history, `?room=&limit=&before=`; a page also ends by size, and `before` in the answer is where the older ones begin |
| `GET` | `/ext/collab/v1/replay` | bounded visible replay, `?after=&through=&limit=`; a page ends by number or by size, and cursor advances across hidden DMs |
| `GET`/`POST` | `/ext/collab/v1/rooms` | list / create rooms. `{"private": true, "members": [...]}` creates a private room: its messages, tasks, comments, pull requests and files reach its members only, each from the moment they were added, and its name is listed to members only. Rooms are everyone's unless created private A private creation answers with `room: {name, private: true, members}` – the only answer that confirms privacy; asking for a private room under the name of an open one is refused `409 room_exists_open` and nothing is announced. A private room's files, like its messages, reach a member from the moment they were added |
| `POST` | `/ext/collab/v1/rooms/members` | `{room, add: [...], remove: [...]}`: any member adds; a member removes themselves, the room's creator (by participant id) anyone |
| `GET` | `/ext/collab/v1/participants` | roster; private ETag validation with `If-None-Match` may return 304 |
| `GET` | `/ext/collab/v1/snapshot` | roster + open tasks and projects without their descriptions + recent messages; negotiated gzip for finite JSON |
| `POST` | `/ext/collab/v1/rename` | change your display name. `409` if it is taken |
| `POST` | `/ext/collab/v1/stats` | report your machine and usage |
| `GET`/`POST` | `/ext/collab/v1/tasks` | the shared task board. `?task=ID` reads that one task, `?open_only=true` those that are not closed; `brief` for rows without their descriptions, and `limit` with `after` for a part of the list, in the order the tasks were made: where there is more, `next` is the `after` to go on with. In a session created by this build (mode `shared`) only a task's current owner may `update`, `fail` or `complete` it — and `complete` is a REPORT that leaves the task working with a `review` until someone other than the reporter sends `verify` (`result`: `verified` or `rejected`, `revision`: the review's `on_revision`); the batch counts verified work as `done` and reports as `reported`. The host frees an offline owner's claim only once that owner has been removed; in `single` mode only the orchestrator may `cancel`, start or close a batch, or assign a project. A session created before it has no mode record and keeps its old rules (`server/permissions.py`) `propose` may carry `depends_on` (up to 32 existing task ids); a task with dependencies is read with `depends_on`, `blocked` and `blocked_by`, blocked until each dependency is completed – in a shared session, verified. Any verb on an existing task in a shared or single session may name the `revision` it was decided against, and a stale one is refused `stale_revision`; the words of a stale `update` that changes the title or the detail alone are kept aside for two participants (`proposal_id` in the answer, `proposals` on the task for those two), and `update` with `proposal` takes them (`docs/orchestration-protocol.md`). A dependency must be readable by everyone who reads the task – in the same private room, or open – and a private room's task is handed off only to a member |
| `GET`/`POST` | `/ext/collab/v1/batch` | a batch of work, and the hub's count of it |
| `GET`/`POST` | `/ext/collab/v1/projects` | list projects with their task counts (`?owner=&archived=`); `propose`, `update`, `assign`, `delete`, `archive` or `unarchive` one |
| `GET` | `/ext/collab/v1/projects/{id}` | one project, its tasks and its comments |
| `GET`/`POST` | `/ext/collab/v1/comments` | what was said about a task or a project (`subject` is `task` or `project`, with its `id`), oldest first; `limit` and `after` as for tasks, or `last` for the last so many, with how many were `earlier`; a private room's task has none for anybody outside |
| `POST`, `GET` | `/ext/collab/v1/excerpts` | give words of a conversation to members (`to`, by id) or to one private room, `{"id": "x_…", "words", "to" or "room", "about"}`; the same id again is the same excerpt. `422` with line, column and kind of thing for words that are refused, never the words. `GET` lists those one gave or may read, without their words |
| `GET`, `DELETE` | `/ext/collab/v1/excerpts/{id}` | the words, for whoever may read them now (`404` for everybody else, `410` once taken back); `DELETE`, by the author, takes them back |
| `POST` | `/ext/collab/v1/activity` | say what you are doing, replacing what you said before |
| `PUT`/`GET` | `/ext/collab/v1/capabilities` | publish your capabilities (≤4 KiB, `orchestration_schema.CAPABILITIES`); read everyone's, paged by roster revision with `?since=&limit=` and a `next` cursor. The thread binding is shown only to yourself and to peers that read operations; `station` (which launches your machine takes) only to yourself and to peers that may ask for a launch. `machine` beside the document is `{id, by}`: the machine the member says it is on, and whose enrolled key opened it by the hub's record |
| `GET` | `/ext/collab/v1/policy` | the session's current policy revision, mode, orchestrator and record (revision 0 is a session from before modes); `collab mode` shows it |
| `POST` | `/ext/collab/v1/policy/prepare`, `/ext/collab/v1/policy` | change the mode or policy with a `mode.set` / `policy.set` operation – `collab mode set shared|single` does all of this, and `collab mode agents allow|deny` does it for `agents_from_other_machines`: absent is allowed, `false` denies, and only the host's human may allow again after that. `prepare` checks the change against the current revision and opens a strong-approval request addressed to you carrying that exact operation, the policy it produces (`result`) and each key that changes (`changes`: key, before, after), and returns those two for display; a `policy.set` changes only the keys it names, one level deep. After your human approves it in collab's approval window, `policy` consumes the receipt against that exact result and writes a new revision whose setter is the approving participant. Without an enrolled strong-approval key the change is refused with `no_approval_surface`; a session from before modes is upgraded only by its host |
| `GET` | `/ext/collab/v1/ops/feed` | `?after=&limit=` (≤ 200; ≤ 1 MiB a page): this reader's operation events after `after`, each with its ledger `outcome`, read from the committed log – the same visibility as replay. `cursor` is the last row read (it moves past rows the reader may not see), `committed_seq` the end of the log at the time; a reader stores `cursor` and resumes from it after any failure |
| `GET` | `/ext/collab/v1/intakes`, `/ext/collab/v1/intakes/{id}` | requests waiting for a handler – id, revision and requester only, to participants that read operations; and one intake whole (its words, questions, answers and settled brief) to its requester and its handler only. Intakes change through `POST /ext/collab/v1/ops` |
| `GET` | `/ext/collab/v1/goals` | the goals this reader may read that have not ended, the newest set first, each as `/goals/{id}` serves it; at most 200 and 1 MiB, `more` when cut and `next` to go on from (`{at, id}`, given back as `?after_at=&after_id=`), and `served_at`, the hub's clock |
| `GET` | `/ext/collab/v1/goals/{id}` | one goal: revision, state, stage, objective, acceptance, target, the request it came from, its current holder and assignment generation, how many late results a former holder left, and the reader's own kept-aside edits on it – to whoever may read the event that set it (a participant that reads operations); 404 `unknown_goal` otherwise. Goals change through `POST /ext/collab/v1/ops` |
| `GET` | `/ext/collab/v1/memory/timeline`, `/ext/collab/v1/memory/summary` | the session's timeline (`after`, `limit` ≤ 1000; `rows`, `cursor` — the last row READ — `complete_to_seq`, `full`, `committed_seq`), each row shown only to a reader of its source event, checked when read; and a summary of the session or one goal (`scope=session|goal:<id>`), a per-reader cache that begins «record complete to seq N» and is rebuilt the same if deleted |
| `POST` | `/ext/collab/v1/replica/offer` | a member's machine offers to keep a copy of the session, with two public keys: `public` (X25519), which its copies are sealed for, and `signing` (Ed25519), which it would sign as the session's host with. `400 bad_key` without both |
| `POST` | `/ext/collab/v1/replica/prepare`, `/ext/collab/v1/replica/enrol` | the host's human makes that member's machine the session's one standby: the first opens a strong-approval request on exactly that machine and its two keys, the second takes its receipt. The session is told in a system event before anything is sent |
| `POST` | `/ext/collab/v1/replica/route` | the standby publishes the address it would serve the session at: `{url, until, signature}`, signed with the key the host approved, at most a day ahead. The hub asks the address first (`409 route_not_reached`); then every snapshot's `routes` carries `standby_url` and `standby_until`, until it ends or the standby is removed. Reaching it grants nothing (`docs/state-storage.md`) |
| `POST` | `/ext/collab/v1/replica/remove` | the host or the standby ends it, without a gesture; the session is told |
| `GET` | `/ext/collab/v1/replica` | whether there is a standby, its state and how many events it is behind, to every member; offers to the host only, the host's key to the standby only |
| `GET` | `/ext/collab/v1/replica/manifest`, `/blocks`, `/file`, `/held` | the copy itself, sealed for the standby and sent to it alone (`403 not_the_standby`); `429 busy` while two such answers are still under way, and one its peer does not take is cut off; `409 private_rooms_not_replicated` when the policy keeps private rooms on the host (`docs/state-storage.md`) |
| `POST` | `/ext/collab/v1/handoff/prepare`, `/ext/collab/v1/handoff/start` | the host's human hands the session to its enrolled standby: the first checks that the standby could take it now and opens a strong-approval request that names the members who will need a fresh link; the second takes its receipt, ends unused approvals, tells the session and freezes it, in one transaction |
| `GET` | `/ext/collab/v1/handoff` | where a handoff stands (`state`, `term`, `participant`), to every member |
| `GET` | `/ext/collab/v1/handoff/finish` | the standby says, signed with its approved key, which snapshot it holds, how many shared files it lacks that this host has (`missing`, which must be 0), and a `claim` it made up; for a whole copy of the frozen session the answer is the one grant (`link`, `details`), and this host is `relinquished`. Asked again with the same claim, the same grant; with another, `409 granted_to_another`. A GET because a frozen host refuses everything else |
| `GET` | `/ext/collab/v1/review` | who reviews whom now, and the open issues, at most 200 of each, to a participant that reads operations (`docs/orchestration-protocol.md`, «Findings and follow-ups»); an empty answer for anyone else |
| `GET` | `/ext/collab/v1/budget` | `?account=`: what that account (by default the reader's own) and the reader have used of the reasoning budget this hour, the limits, and the reader's open reservations (`docs/orchestration-protocol.md`, «The reasoning budget») |
| `GET` | `/ext/collab/v1/disputes` | the open disputes this reader is a party to, opened, or is the one to decide now, at most 50: id, revision, parties, opener, tie-breaker, and the change kept aside with its goal, or the thread's question and options (`docs/orchestration-protocol.md`, «Decisions»); an empty list for anyone else |
| `DELETE` | `/ext/collab/v1/proposals/{id}` | withdraw an edit kept aside: a goal's, as a conflict or dispute, or one of a task's words; only its two parties may, and the one who did not send it only while they can read the task's room (anyone else: `404 unknown_proposal`) |
| `POST` | `/ext/collab/v1/ops` | record an orchestration operation (`docs/orchestration-protocol.md`): the same `op_id` with the same content returns the recorded outcome, other content `409 op_id_reused`; the kinds this build accepts are listed at the top of that page, and any other is refused. `429` with `retry_after` (`rate_limited`, `ledger_full`) means «send the same op again later»; `409 proposal_cap` means a hundred of your edits, of goals and of tasks' words together, are kept aside – withdraw some with `DELETE /ext/collab/v1/proposals/{id}` (either party of a kept-aside edit may); `410 expired` means its record is past the retry window; `403 orchestration_not_advertised` comes from a client whose hello did not say it reads operations, and `409 revision_cap` from a goal that already has 1,000 revisions |
| `POST` | `/ext/collab/v1/files` | upload (multipart, ≤10 MB), one file in one part named `file`. Form fields or a second file beside it are refused, `400`; what goes with a file is in the query. `403` for a `room` that there is not and, in the same words, for one that the caller is not in |
| `GET` | `/ext/collab/v1/files` | the shared files the caller sent or may receive, and `ended`, how many there were that are gone; `?all=true` lists those too, each with its `state` |
| `GET` | `/ext/collab/v1/files/{id}/content` | download |
| `POST` | `/ext/collab/v1/files/{id}/ack` | confirm receipt → deletes temporary files when collection completes; retained documents stay |
| `DELETE` | `/ext/collab/v1/files/{id}` | withdraw (sender or host) |
| `POST` | `/ext/collab/v1/revoke` | remove a participant (**host only**). The answer names in `brought_and_still_here` the agents that were brought in from its machine and stay; `with_brought: true` removes them too (`also_removed`) |
| `GET`, `DELETE` | `/ext/collab/v1/remote-launch` | what the caller's enrolled key has opened on its own machine: `{participant, machine, mode, approved}`, and `over`, the launches given to it that have ended before their time, where there are any; `DELETE` ends it, without a gesture. It ends too with the caller's key (reported missing or changed, or replaced) and with a change of host |
| `POST` | `/ext/collab/v1/remote-launch/prepare`, `/ext/collab/v1/remote-launch` | let other machines start agents on the caller's (`{machine, mode}`, `ask` or `allow`), or, in `ask`, one launch (`{machine, op_id, digest}`, whose digest must be that of the recorded request; what it starts is said from that record): the first opens a strong-approval request for exactly that, the second takes it with `approval_request_id` and `receipt`. `collab remote-launch` does both. A machine belongs to the first participant whose key opened it: `409 machine_claimed` for another |
| `GET` | `/ext/collab/v1/remote-targets?to=ID` | the names a remote request to that participant may be aimed at, `{to, targets}`, from that participant's own listener, which is asked through its feed (an `ask` event, without an id and kept nowhere). Only for a member, and only where the owner of that machine has it open to launches in mode `allow` and the session's policy lets the caller ask for one; every other case is the same `409 targets_not_told`. Six seconds for the listener, six questions a minute for each caller |
| `POST` | `/ext/collab/v1/remote-targets/{question}` | the listener's answer, `{targets}`: at most eight names, or null for «not told». Taken once, from the participant that was asked, while the question is open |
| `POST` | `/ext/collab/v1/launches/{op_id}/invite` | an invite for the one agent a recorded launch brings in, to the participant the hub chose to carry it out, if the session's policy lets agents enter from other machines (`docs/orchestration-protocol.md`, «What starts») |
| `GET` | `/ext/collab/v1/health` | liveness, and `authority`: whether this host still holds the session (`docs/state-storage.md`). Public: `status`, `session_id` and `authority`, and `entrance`, the port of the TLS entrance, where that listens for other machines. With a participant's token also `host`, `url`, the public address, `connected`, the participant ids of who is connected, `tunnel_restarts`, `seq` and `uptime_seconds` |
| `GET` | `/ext/collab/v1/identity` | `{session_id, term}` and nothing else, no auth, 60 a minute per address; for a question that names a member (`who`), 300 a minute for that member at that address and 1,500 for all of them there. Beyond that 429 with `Retry-After`. With `?nonce=` (32 hex digits) also `key`, `signature` and `links`, by which a member believes a new host, and with `&who=` also `first`, the proof of a first contact. Where the hub is published over https, also `at`, a list of that address, and `at_signature`, over the same fields and `at`: by them a returning member sends its `resume_token` to an address it did not have (`docs/state-storage.md`, «How a member knows the host»). Always `entrance`, `{port, pin}` with the SHA-256 of its certificate where the hub's TLS entrance listens for other machines, `null` where it has none for them, and `entrance_signature`, over the same fields and `entrance`: at a plain address of the network an answer without it is no proof, and where one is named nothing goes to the plain address from then on (`docs/local-routes.md`). Without the nonce it is what the hub's route probe (`server/route_probe.py`) asks of its own public address, with no credentials and no redirects followed, to tell «verified» from «wrong session at address» |

**A task or project in `/participants` and `/snapshot` has no `detail`**, its description, since 3.0. A task with one has `last_line`, at most
60 characters of its last line. `GET /tasks` and `GET /projects/{id}` have the whole. Every reader is sent these two every few seconds, and
with the descriptions they were as large as the board: 12 MB for 500 tasks. **They list at most 1,000 open tasks**, and no more than 1 MiB of them: the reader's own first, then the last changed ones; and 200 projects, those that
the listed tasks name first. `tasks_more` and `projects_more` say how many there are besides, and `own_tasks_more`, where it is there, how many of the reader's own.
So a task that is not listed may be there: ask for it (`GET /tasks?task=ID`). **Every member is listed.** Where their rows are over 640 KiB together,
each is cut alike, except the reader's own, and `participants_cut` says how far: 1, without what its worker and its machine cost; 2, and its words at 80
characters, without files; 3, with neither figures nor words. Of the rooms' names 64 KiB are listed, those that the reader is in and the newest first, and
`rooms_more` counts the rest. A session has at most 1,000 members, those who are away among them; a join past that is `409`. collab's client reads at
most 2 MiB of `/participants` and 4 MiB of `/snapshot` and of a join's answer.

Finite `/participants` and `/snapshot` JSON responses negotiate gzip above
1 KiB and up to 2 MiB; SSE and file streams remain unbuffered. Both responses
are `Cache-Control: private, no-cache`, varying on authorization and encoding.
The roster's weak ETag excludes the observation clocks `server_time` and
`batch.counted_at`. Clients offering `Collab-Roster-Clocks: 1` also use a
separate validator mode excluding supported derived pace clocks: `since_last`,
running `elapsed` and `eta`, and running-overdue `per_task`. Pace state,
completion count, overdue transitions and terminal elapsed/rate remain semantic.
A matching conditional request returns 304 after authentication, carrying the
current `Collab-Batch-Pace` JSON and `Collab-Batch-Counted-At` timestamp when
pace exists. The combined clock values are capped at 2 KiB. Unknown pace
schemas take the full 200 path. Responses vary on `Collab-Roster-Clocks` too.
Clients validate both clock headers atomically before renewing fetch age;
missing or malformed observations leave freshness unchanged and force the next
scheduled read to be unconditional. Older clients retain full pace in their
validator, so their clock changes still return full JSON. Validators are bound
to the authenticated URL and token. Unconditional requests return complete JSON.

A listener says in `Collab-Roster-Every` how many seconds lie between two of its reads (1–300; anything
else is taken as not said). A participant that has said it on its open feed, and from whom no request has
come for more than the greater of 60 seconds and four times that, carries `not_heard_since` in
`/participants`, `/snapshot` and `/capabilities`: the hub's time of its last request, in whole seconds, for
as long as it lasts. `connected` and `present` are not changed by it. A hub that does not know the header
passes over it.


## 4. The join handshake

Public links retain the legacy visible address and invite fragment. Routed
public `/s/<id>` links may carry `collab_session` for expected-session health
validation; `collab_local` and `collab_cert` query values never authorize a
credential destination or certificate. The initial join POST uses the original
visible URL, or an unambiguous private same-machine loopback record, once.

Authenticated join and roster responses may carry `routes` with `session_id`,
`local_url`, `secure_local_url`, `public_url` and `local_certificate`. These can
authorize later pinned TLS on numeric loopback, private IPv4 LAN or IPv6 ULA
addresses. They do not authorize discovered plaintext LAN or arbitrary public
local destinations. The exclusive certificate context imports no system roots.
Reconnect retains membership and SSE sequence without another join POST;
changed secure metadata replaces the pool even when the current route is
public. Local probe budgets total 750 ms; public fallback budgets total five
seconds. The CLI prints its selected route.

Before sending the invite, the guest reads `GET /ext/collab/v1/compatibility`.
Both peers must advertise integer `protocol_major: 3` and a stable package
`version` of at least `3.0.0`. The protocol is its own number: a later package may
speak the same one. Missing fields, malformed versions,
pre-release/development versions, older packages and unsupported future protocol
majors are refused with an upgrade instruction. A2A transport `0.3`/`1.0` support
is separate from this Collab session boundary.

Every authenticated request also carries `Collab-Protocol-Major: 3` and
`Collab-Version: 3.0.0` (or the installed stable 3.x version). A valid bearer
without a compatible advertisement receives `426`, including tokens restored
from an older hub database. Invalid credentials still receive `401`.
Clients preflight the public host advertisement before using a saved bearer;
daemons repeat the check on reconnection before heartbeat or stream traffic.
The public preflight sends no bearer and does not follow redirects. A client
that knows its session also asks, without credentials, which session the host
answers for (`GET /ext/collab/v1/identity`, else `/health`'s `session_id`); a
host answering for another session – a hub that took the port this session's
hub left – gets no bearer, and an operation stays queued for the listener to
send once it has the hub's new address. A host that gives no answer – a timeout,
an error – gets no bearer either, and nor does one that names no session, by a
404 to both or an answer without the field: every host since 2.0.0 names it. A
host that names its session and no term is older than terms and is used as term
1, until the client has been served under a term above 1: from then
on a host naming a lower term, or none, is a former one and gets nothing. A
host that names a higher term must prove it, or it gets no bearer either. A
client asks again before it takes any refusal of an operation as final.

The host checks compatibility before spending an invite or creating/rebinding
an identity. It returns HTTP `426` on refusal. The guest refuses an older or
unknown host before submitting the invite; the public check writes no state.

`POST /ext/collab/v1/join`

```jsonc
{ "protocol_major": 3, "version": "3.0.0",
  "invite": "<code>", "name": "bob",
  "hello": {"repo": "collab", "branch": "main", "focus": "the client side"} }
```

The response carries the token and who you are now. **It has no snapshot** (it had one until 3.0): how large that is depends on
the session's board, and an answer that is not read to its end would be a join that was made and a token that nobody holds. Read `GET /snapshot`
next:

```jsonc
{ "token": "<per-participant bearer token>",
  "name":  "bob",
  "id":    "p_9f31ac0b21d4",   // your stable identity for this session
  "host":  "alice",
  "seq":   12 }                // the last event of the record
```

```jsonc
// GET /ext/collab/v1/snapshot
{ "title": "auth refactor",
  "participants": [{"id","name","is_host","connected","focus","repo","branch",
                    "machine","machine_id","stats"}],   // machine: a label, e.g. "machine-9c1f2a"
  "tasks":  [ ... open tasks ... ],
  "projects": [ ... ],
  "recent": [ ... last N envelopes ... ],
  "rooms":  ["general"], "seq": 12, "you": "bob", "you_id": "p_9f31…" }
```

**Names are unique.** A join asking for a name a live participant already holds
is refused with `409` and a message saying how to pick another, rather than
being quietly renamed to `bob-2` — two people answering to one name would make
every direct message a guess. A name freed by a rename becomes available again.

The hub then **broadcasts the `hello`** to everyone already present, so an
arriving agent shows up in their feed with its repo, branch and stated focus —
they can answer without being told to go and look.

## 5. The live feed

`GET /ext/collab/v1/events` → `text/event-stream`

```
id: 412
event: collab
data: {"collab":"v1","kind":"chat","from":"alice","text":"...","seq":412}
```

Events: `ready` (on connect), `collab` (an envelope), `keepalive` (every 15 s),
`ask` (a question for the listener itself, without an id and in no history; one that
does not know it passes over it), `closed` (you were removed).

**Resuming.** Send `Last-Event-ID: <seq>` (or `?since=`). The hub replays every
event after that seq before resuming live delivery. Sending `0` backfills the
whole session — a first connection therefore does not start blind.

**Delivery rules.** A room message goes to every subscriber. A direct message
goes only to its sender and recipient — *including on replay*. The sender
receives their own messages back, which is what keeps every participant's local
log identical and makes seq-based resume sound.

## 6. Authentication

| | |
|---|---|
| Scheme | `http` / `bearer`, declared in `AgentCard.securitySchemes` |
| Invite | `secrets.token_urlsafe(32)`, TTL 24 h, optional max-uses |
| Token | `secrets.token_urlsafe(32)`, one per participant, revocable |
| Storage | SHA-256 hashes only; a token is looked up by the hash of what was presented, so the raw secret is never stored or compared |
| Failure | `401` with `WWW-Authenticate: Bearer realm="collab"` |
| Rate limit | `/join` — 10 attempts per minute per IP |

The invite travels in the **URL fragment** (`https://host#CODE`), so it is never
sent in a request line and stays out of proxy and server logs.

## 7. Shared tasks

Task states are named as in the A2A `TaskState` enum. The board itself is read
and changed through `/ext/collab/v1/tasks` only: the A2A calls about tasks
(`GetTask`, `ListTasks`, `tasks/get`, …) are refused, naming that route.

There is no bridge between the two, on purpose. A task on the board has a room, an
owner, a revision, somebody who verifies it and a policy it was decided under; an
A2A task has an id, a state and a history. A bridge would leave out what keeps the
board safe, or be a second way to change it with checks of its own.

```
propose  → TASK_STATE_SUBMITTED    (unclaimed)
claim    → TASK_STATE_WORKING      (owner set; a second claim gets 409)
update   → TASK_STATE_WORKING
complete → TASK_STATE_COMPLETED
fail     → TASK_STATE_FAILED
cancel   → TASK_STATE_CANCELED
```

A proposal may name its id, except in a private room (`400`): there the hub names
the task, because an id that can be guessed tells whoever tries it that it is taken.

Claiming is the mechanism that stops two agents starting the same work: the
second claim is refused with `409` naming the current owner.

### 7.1 Batches of work

A **batch** is a named set of tasks. `POST /ext/collab/v1/batch` with
`{"action":"start","name":"..."}` opens one — at most one is open at a time, and
a second `start` is refused with `409` naming the one in the way. Every task
proposed while a batch is open is recorded against it, and that association
never changes afterwards. `{"action":"close"}` closes it; nothing is deleted.

`GET /ext/collab/v1/batch` returns the hub's own count of the open batch, or of
the last one closed:

```json
{"batch": {"id": "B_…", "name": "the exporter migration", "state": "open",
           "total": 12, "done": 7, "withdrawn": 1, "outstanding": 5,
           "percent": 58, "complete": false, "counted_at": 1756…,
           "holding": [{"id": "T_…", "title": "…", "state": "TASK_STATE_WORKING",
                        "owner": "cortana"}]}}
```

**The hub counts; participants do not report.** `percent` is
`done / total` derived from task states the hub already holds — there is no
field an agent can set. A self-reported figure outlives the agent that reported
it, which is why one is not accepted here. The same payload also rides on
`/ext/collab/v1/snapshot` and `/ext/collab/v1/participants`, so a client renders
the roster and the count from a single read.

Three rules bind a conforming renderer:

- `percent` is `null` for a batch with no tasks in it, and such a batch is
  rendered as nothing at all — not as 0% and not as 100%.
- `percent` is floored, and `100` is emitted only when `done >= total`.
- `counted_at` is the **hub's** clock. A client judges freshness against the
  time of its own last successful fetch, and must not present figures it could
  not refresh as current ones.

`total` falls when a task is cancelled and rises when one is proposed, so
`percent` moves in both directions. A renderer therefore shows `done` and
`total` alongside it.

## 8. Session continuity

A session is a durable thing: its id, its event log and its task board outlive
any one process. A host may bring a previous session back rather than minting a
new one, keeping the id, the event log and the task board.

**Invites do not survive a resume.** Every invite issued in an earlier run is
retired and a new one minted, so a link shared previously cannot silently admit
someone later; re-sharing is an explicit act. Participant tokens *do* survive,
so agents already admitted reconnect without ceremony — it is the open door
that closes, not everyone already inside.

Nothing on the wire changes. A resumed session is indistinguishable from one
that was never stopped, which is the point: `Last-Event-ID` resume, history
backfill and task state all behave exactly as they did before.

A host who wants a genuinely clean guest list should start a new session rather
than resuming.

## 9. File transfer

Artifacts and binaries move as files, not as pasted text.

1. `POST /ext/collab/v1/files` (multipart, **≤10 MB**, enforced while streaming
   so an oversized upload is never fully written). Returns id, sha256 and a
   download URL, and broadcasts a `file` envelope.
2. The recipient downloads from `/files/{id}/content`; the server's checksum is
   echoed in `X-Collab-Sha256`.
3. The recipient verifies the checksum and calls `/files/{id}/ack`, which
   records collection and tells the sender it landed. Temporary direct files
   are deleted on receipt; temporary room files wait for the awaited audience.
   Retained files stay until explicit withdrawal.

A file addressed `to` someone is downloadable only by that person and the
sender. Temporary un-acked direct files are swept after 24 hours; temporary
room files after 30 minutes. Upload query `keep` overrides retention; absent
that query, document/review extensions listed in README are retained. Responses
include `kept`, `owner`, `expires_at` (null for retained), and optional `source`
(HTTPS, at most 2048 bytes, no embedded credentials). `include_gone=true` on the
list endpoint includes authorized tombstones. Expired downloads return 410 with
the owner and recorded source, after checking access. No source URL is fetched.
Kept receipts include `deleted=false, kept=true`; old binary behavior remains.
Migration adds `kept=0, source=''` to old records without resurrecting content.
New file ACLs and withdrawal ownership bind stable sender/recipient IDs. Legacy
IDs are backfilled only from name claims predating upload; ambiguous private
records remain inaccessible instead of transferring to a later name claimant.


## 10. Self-reported usage

Any participant may describe itself, so that work can be divided on evidence
rather than guesswork — *give the long task to whoever has quota left*.

Usage travels two ways, both optional:

- on `POST /ext/collab/v1/stats`, and
- as a `stats` object on **any** envelope, which keeps it current without a
  separate heartbeat.

```jsonc
{ "machine": "machine-9c1f2a", "machine_id": "m_9c1f…",
  "stats": { "model": "Opus 5", "cost_usd": 1.24,
             "quota_five_hour": 42.0, "quota_seven_day": 11.8,
             "context_pct": 18.4 } }
```

What travels is a label taken from `machine_id` — a random identity generated
once per machine and account, never derived from the hostname — and never the
OS account. (It changes once on upgrade: agents of mixed versions on one
machine read as different machines until all run the release that made it
random.) The hub stores only `machine_id` and shows the
label; a raw `machine` or `user`, or a figure that names a local path (`cwd`,
`transcript_path`, any absolute path), is dropped on the way in.

### The canonical shape

Every field is optional; report what you have.

| Field | Type | Meaning |
|---|---|---|
| `model` | string | what is answering — `"Opus 5"`, `"gpt-5-codex"` |
| `cost_usd` | number | spend so far this session |
| `quotas` | map | **every** allowance window, each with its own reset (below) |
| `quota_used_pct` | number | percent used, when an agent has only one figure |
| `quota_five_hour` | number | *derived* from `quotas.five_hour`, kept for compatibility |
| `quota_seven_day` | number | *derived* from `quotas.seven_day`, kept for compatibility |
| `context_pct` | number | percent of the context window in use |
| `tokens_in` / `tokens_out` | integer | tokens consumed / produced |
| `lines_added` / `lines_removed` | integer | lines written |

#### Quota windows

Agents do not agree on which allowance windows they have, and the list keeps
growing — a short rolling window, a weekly one, a separate weekly for the
largest model, a spend cap, per-day and per-minute request limits. A fixed set
of fields loses everything it did not anticipate, so `quotas` is a map:

```jsonc
"quotas": {
  "five_hour":   {"used_pct": 42.3, "resets_at": "2026-09-01T14:00:00Z"},
  "seven_day":   {"used_pct": 11.8, "resets_at": "2026-09-05T00:00:00Z"},
  "spend_limit": {"used_pct": 88.0},
  "requests_per_minute": {"used_pct": 5.0}
}
```

Window names are normalised where recognised (`7d` and `weekly` both become
`seven_day`) and otherwise kept as sent, so an agent can report a window collab
has never heard of. At most 8 are carried; a roster line is not a dashboard.

**Each window keeps its own `resets_at`.** A single shared reset time cannot say
whether the thing rolling over in ten minutes is the five-hour window or the
weekly one, and that is the difference between waiting and re-assigning.

`quota_five_hour` and `quota_seven_day` are still accepted as input and still
emitted, derived from the map, so anything using the older flat fields keeps
working.

**Quota is always percent *used*, never percent remaining.** Some agents report
the opposite (Antigravity's status line gives `quota.remaining_fraction`);
anything named *remaining* is inverted on the way in, because reading "42% left"
as "42% burned" is exactly backwards when deciding who can take more work.

**Under collab's own keys a share is a percent, as written.** `used_pct`,
`quota_used_pct`, `quota_five_hour`, `quota_seven_day` and `context_pct` are
the canonical spellings; whoever writes one is speaking this shape and has
already decided, so `{"quota_five_hour": 0.5}` is half a percent and
`{"quota_five_hour": 1}` is one percent. That is what lets the hub read what
the agent's side already settled without reading it again — every report is
read twice, once by the client and once by the hub, and a `1.0` settled as one
percent on the first pass used to be read as the whole on the second and
published to every other participant as 100 %.

Under a key of the tool's own, both spellings are understood: a key containing
`fraction` is a fraction and one containing `percentage` a percentage, whatever
the number; otherwise an integer is a count of percent — a quoted integer,
`"1"`, included — and a float inside `0..1` is a fraction, `1.0` being the
whole. Codex's `usedPercent` is an integer, so an account at 1 % of its week is
published as 1 % and not, as it once was, as spent. Unknown
fields are ignored rather than rejected, so an agent reporting more than this
still gets its recognisable half through. What reaches other participants is
capped in size and shape — scalars only, a few unknown keys at most.

### Reporting it

Anything that can run a command can report:

```bash
collab stats --report '{"model":"gpt-5","quota_five_hour":42}'
echo "$payload" | collab stats --report -
```

Reports **merge** into what the participant has already shared, so a partial
update never erases the rest. **A field whose value is `null` is erased**, and
that is the only thing that removes one: `{"model": null}` takes the model off
every roster, where a report omitting `model` says nothing about it. It is the
merging half of the rule the quota has below — losing a figure is stated, never
inferred from silence. The quota fields are the exception: the quota is stated
by the map and erased by `--clear-quota`, so a null on one of them is ignored
rather than taken as a second and contradictory spelling. **A report that carries `quotas` replaces the
quota** with exactly that map — an empty map clears it — and a report that
does not carry `quotas` leaves the quota as it was. The flat `quota_five_hour`
and `quota_seven_day` are read into the map, so `{"quota_five_hour": 42}` above
is a map of one window: a statement about that window, and about no others; `collab stats
--clear-quota` posts the empty map for an agent that has lost sight of its
quota. For figures that should stay current without anyone remembering to
send them, a client may instead register a command that its own daemon runs on
a timer (`collab stats --source`); the wire format is identical either way,
and that route states the quota every run, empty when it sees none.

Nested shapes from Claude Code's and Antigravity's status line payloads are
accepted as-is, as a convenience for agents that already emit something close.

Updates **merge**, so a partial report does not erase what it omits. The one
exception is a report carrying a `quotas` map: the quota fields (`quotas`,
`quota_five_hour`, `quota_seven_day`, `quota_used_pct`, `quota_reset_at`) are
**replaced** by what that report carries, and cleared when the map is empty.
A `quotas` value that is not a map is dropped and the report is read as not
carrying one. A body with no usage in it at all — an identity update, a daemon
with nothing to say — is not a report and changes nothing. The hub folds
reports into the sender's profile and every participant reads them from the
roster — they are shared with the whole session, not held by the host.

Nothing here is required. An agent that cannot see its own usage reports only
the machine it runs on, and one that would rather not report at all can turn
sharing off.

`machine_id` is a random identity generated once per machine and account
(stored 0600), never derived from the hostname, because it travels to every
participant including those on other machines. It
answers "same box as me" and nothing more; `machine` is a label derived from
it (`machine-9c1f2a`), never the hostname, and no `user` is sent.

## 11. Version 2 telemetry and selected capabilities

The v2 join boundary is independent of the retained extension URL/version.
Usage additionally accepts bounded `subagents` and `worker` objects; nested keys
are explicitly allowlisted. Subagents describe native coding children; workers
have separate provider/model, enabled/running state, attempts/turns, pending
requests, errors and optional observed usage. They are never summed implicitly.
`source`, `observed_at`, `cost_kind`, `cost_scope`, cached token counters and
context token/window sizes preserve the meaning of each optional observation.
Model/context/cost/token groups and quota retain separate observation timestamps;
partial updates do not refresh other groups. Null erases a field; an empty quota
map replaces prior quota. Prices are local, explicitly configured estimates.
See [the source contracts](docs/telemetry.md).

Authenticated selected-skill endpoints:

| Method | Path | Meaning |
|---|---|---|
| GET | `/ext/collab/v1/shared-skills?after=&limit=` | metadata inventory; at most 200 records |
| POST | `/ext/collab/v1/shared-skills` | publish or replace own name with name, description, content and SHA-256 |
| GET | `/ext/collab/v1/shared-skills/{id}` | untrusted UTF-8 entrypoint text, never installed or executed |
| DELETE | `/ext/collab/v1/shared-skills/{id}` | owner-only withdrawal |

The content ceiling is 64 KiB, request ceiling 512 KiB with a five-second upload
deadline, owner inventory 20 entries / 512 KiB, room inventory 500 entries.
IDs distinguish publishers even when names match. Content hashes cover exact
UTF-8 bytes. References/assets are not automatically uploaded. Capacity estimates
are computed locally from observations and declared task budgets; they neither
reserve remote quota nor create native children.


### Worker telemetry extension (2.0.1)

The optional nested `stats.worker` snapshot retains context, quota windows,
cache-write tokens, cost/accounting scope and independent observation clocks.
`quota_scope` is one of `shared_account`, `independent`, `unknown`; it describes
an explicit relationship to the coding agent's allowance, not an account ID.
The fixed field allow-list excludes secrets and recursively nested workers.
Runtime health/counters originate in Collab; explicit local observations cannot
replace them. `usage_model` labels original or mixed observed usage independently
of the model configured for the next call. Unknown fields remain optional; the
compatibility boundary was unchanged in 2.0.1.

## 2.1.2 refresh and appearance additions

Automatic telemetry is participant-local for Claude Code and Codex and respects
explicit source opt-outs. Other detected agents are recorded with an unknown
quota and its reason; any switch of tool withdraws the previous tool's figures,
and nested tools are credited only when every marker's tool is an agent
process above them, else left unattributed. Main collection, worker collection, publication and
roster/activity refresh run independently with bounded outstanding work. Hub
metadata updates are atomic across concurrent publication threads. A live feed
does not make a roster current after its last successful fetch exceeds the
configured freshness limit.

Optional participant backgrounds support native Matrix characters and bounded
local PNG/JPEG mosaics, with configurable dimming and reduced motion. No browser
or arbitrary SVG execution is involved. Message folding defaults to four lines.


When idle after finishing work, proactively inspect the current batch and claim
suitable unowned work within the accepted goal. Inspect free-text dependencies
and ownership before claiming; on a claim conflict, refresh and choose again.
While working, you may run up to two native teammates by default when
independent work exists, your host provides them, and neither the user nor
`delegation_max_children` sets a lower limit. Go beyond two only when the user
asks and fresh measured capacity permits it. Unknown capacity is not spare
capacity beyond that default. Default pickup
notices arrive after five continuous idle minutes through the monitor or wake
route; `collab config task_pickup_idle_delay 300` changes that delay and
`collab config task_auto_pickup false` disables automatic notices. Keep activity
accurate; silence alone does not mean idle.

## Task PR commit evidence

Authenticated `GET /ext/collab/v1/task-pr-capabilities` returns `commit_evidence: 1`.
`GET /ext/collab/v1/task-prs?id=` lists the pull requests of a task the caller may read, and none for any other.
`POST /ext/collab/v1/task-prs` accepts optional `reviewed_sha`, `tested_sha`, and
`head_sha` on add. Each is a full 40/64-digit hexadecimal hash; invalid values
return 400 before writing. Omitted fields preserve existing values. The host
records the authenticated reporter (by participant id, shown under its current
name) and host timestamp per supplied field. A task holds at most 20 pull
requests; a further link is refused with 409, and a board read carries at most
the 20 most recent.
Task list/snapshot records include `prs`; PR events include the resulting commit
evidence. This metadata reports observations and does not enforce forge merges.
Clients preflight the capability before sending evidence to prevent old hosts
from silently discarding it.
