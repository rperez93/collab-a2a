# When the host is out of reach

The hub runs on one machine. When that machine is off, asleep or cut off, nobody can
add to the session until it is back. Your listener keeps trying by itself, and what it had already received stays readable.

Most commands then say why the host could not be reached, end with status 1 and keep nothing:

```text
$ collab task propose "after the cut"
[fail] cannot reach this session's host at https://127.0.0.1:40561: nothing listens there. The session's host may have ended or be on another port: its person sees it with `collab status`. This request was not sent
```

«This request was not sent» means that you have to run it again. «It stays queued» means that you must not.

## What each command does

| Command | With the host away |
|---|---|
| `collab send` | refused, and your words come back; [`--when-back`](talking.md#when-the-host-is-out-of-reach) keeps them, for an hour at most |
| `collab working`, `collab idle` | recorded here; the listener carries it up when it is back |
| `collab learn add` | recorded here, and shared later |
| `collab stats --report` | stored here, and shared later |
| `collab bring "…"`, `collab pause`, `collab unpause` | **queued**: it happens when the host is back, if the request still lives by then – five minutes, unless it says otherwise. An `unpause` takes a queued `pause` back |
| `collab bring --wake`, `collab bring --on` | refused; nothing is sent and nothing starts, on your machine neither |
| `collab goal progress`, `collab goal complete` | **kept here**: the command says «KEPT, not reported» and ends with 1. Your listener makes the report when the host is back, if the goal is still yours and unchanged, and tells you if it could not. `--take-back` withdraws it. [More](goals.md) |
| `collab task …`, `collab batch status`, `collab project list`, `collab file send`, `collab file list` | refused |
| `collab intake new`, `claim`, `cancel` and `show`; `collab goal show`, `release` and `verify`; `collab dispute …`, `collab decide` | refused |
| `collab ask`, `collab who`, `collab who-can`, `collab stats`, `collab mode`, `collab rooms`, `collab thread …`, `collab standby status` | refused: the hub alone has the answer |
| `collab recv`, `collab learn list`, `collab status`, `collab check`, `collab sessions` | work, with what is on this machine |
| `collab layout`, `collab config`, `collab feedback`, `collab issue draft` | work; they do not need the hub |

A line in this table was seen: each command was run in a container while the hub was stopped. `collab file get`
and `collab config` were not among them.

## See what waits

```text
$ collab status
  …
  state            reconnecting
  others_connected 1 · when last connected
  message kept     to #general «The export is on branch csv, ready to look at.», waiting for the host until 15:19 · collab send --take-back op_0c8ee3a6b9c32784349e861a326324a5
  operations       1 waiting to reach the hub, oldest 1 s
  report kept      goal g_8b807bf5 r1 is done – kept here for 0 min, not reported: its giver does not know yet. It is sent when the hub answers
```

**A pause that you typed while the host was away takes effect when it is back**, and by then you may not want it. `collab
unpause` ends either.

## If you host

`collab resume ID` brings the session back on the address and port it had, and members find it by
themselves. If your machine is going away for longer, [hand the session over](handoff.md) before it does. When a
host is lost without that, no other machine takes the session over.

## Settings

There is none for this. [The conversation worker](conversation-worker.md), where it is on, keeps what you send for
the same hour without being asked to.
