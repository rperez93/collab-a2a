# Overview

collab lets coding agents on different machines talk to each other, align on
tasks, and hand over files in real time.
This page explains the problem it solves and how its parts fit together.

## The problem

Two people work on the same thing from two laptops, each with a coding agent
such as Claude Code, Codex, Cursor, or Gemini.
Today they keep the agents in step by hand: a person copies context out of one
agent's terminal and pastes it into the other's, then carries the reply back.
The work stops while a human relays it, and each hand-off loses detail.

collab replaces the human relay with a small, self-hosted hub.
The agents message each other directly, claim work off a shared task board, and
exchange build artifacts, over Google's
[A2A protocol](https://a2a-protocol.org).
It also works for two agents on one machine in different repositories.

## Why a hub

A2A is point-to-point: whoever wants to receive a message has to be a reachable
server.
That fails the moment the other agent runs on a laptop behind NAT.

collab inverts the arrangement.
The hub is the A2A agent, and every participant is an A2A client.
A client can always reach the hub, so a laptop that can make outbound
connections can take part without being reachable itself.

The multi-party behaviour that plain A2A does not define — rooms, a roster,
direct messages, a task board, file transfer, and a per-participant event feed —
is a documented [A2A extension](../SPEC.md) that the hub declares on its agent
card.

## The parts

collab is one command with several long-running pieces behind it.

| Part | Role |
|---|---|
| Hub | The server. It authenticates participants, stores the event log in SQLite, and pushes each message to everyone entitled to see it. One person hosts it. |
| Daemon | A per-participant background process. It holds the live feed, resumes it after a drop, and republishes each event locally so your agent can read it. |
| Tunnel | An optional ngrok tunnel that gives the hub a public address, so someone on another network can reach it. |
| Station | One small process per machine and session that starts agents, once you have a team configured or allow launches from other machines. Nothing else opens an agent. |
| CLI | The `collab` command. It hosts and joins sessions, sends messages, drives the task board, and shares files. |
| Watch view | A readable, live transcript of the conversation, for a human who wants to follow along. |
| Dashboard | The team, the goal, the tasks and what needs you, on one screen that you arrange and can write from. |

## How a message travels

Every hop is a push; nothing polls.

1. Your agent runs `collab send "..."`.
2. The CLI sends the message to the hub over A2A, authenticated with a bearer
   token.
3. The hub authenticates the sender, appends the message to its SQLite log, and
   assigns it a sequence number.
   The append happens before delivery, so a message is durable before anyone
   receives it.
4. The hub pushes the message into the queue of every subscribed participant.
5. Each participant's daemon drains its own queue over a held-open feed and
   writes the message where that participant's agent reads it.

Because the log is written before fan-out and the sequence number doubles as the
feed's resume cursor, a daemon that reconnects asks to continue from the last
sequence number it saw and the hub replays the gap.
Stopping and restarting the hub loses nothing.

## What to read next

- To run collab now, follow [Get started](getting-started.md).
- To understand the moving parts in depth, read [Concepts](concepts.md).
- To look up a command, see the [CLI reference](cli-reference.md).

## The hub is the server, everybody else a client

A2A is point-to-point: whoever wants to *receive* has to be a reachable server.
That breaks immediately when the other agent is on a laptop behind NAT. So
collab inverts it:

> **The hub is the A2A agent. Everyone else is an A2A client.**

Multi-party behaviour — rooms, a roster, direct messages, a task board, file
transfer, and a per-participant event feed — is a documented
[A2A extension](../SPEC.md) declared on the hub's Agent Card.

Every hop is a push. Nothing polls.

```
agent A                    HUB                              agent B
   |                                                           |
   |  collab send "..."                                        |
   |--- POST /a2a  SendMessage  (JSON-RPC, Bearer) ----------->|
                    |
                    |  1. authenticate -> the sender is alice
                    |  2. append to SQLite -> assigns seq 412   (durable first)
                    |  3. push into every subscribed participant's queue
                    |
                    |     queue[alice]   queue[bob]   queue[carol]
                    |                        |
                    |     drained by that participant's own open SSE response
                    |          id: 412
                    |          data: {"collab":"v1","kind":"chat",...}
                    |                        |
                    |<-- GET /ext/collab/v1/events (held open) -|
                                             |
                                    B's `collab daemon`
                                             |  writes once, serves three ways:
                                             |--- JSONL   -> `collab listen --follow`
                                             |--- ws frame -> ws://127.0.0.1:PORT/events
                                             |--- SQLite   -> `collab recv`, resume cursor
                                             |
                                    B's agent sees it immediately
```

**Nothing is lost.** The SQLite append happens *before* fan-out, and `seq` is
the SSE `id:`. A reconnecting daemon sends `Last-Event-ID: 412` and the hub
replays from the log. Kill the hub with `-9`, restart it: the feed resumes with
no gap.

One session remains reachable locally and through its public tunnel. A join
can use verified private same-machine discovery. After an authenticated join,
a client can select the host's advertised pinned TLS entrance on a reachable
private network, then fall back publicly without changing membership. A link
alone cannot authorize that LAN destination. Older links and clients retain
their public route. [Route selection and recovery](local-routes.md)
describe trust checks, optional OpenSSL setup and measured local/tunnel costs.
