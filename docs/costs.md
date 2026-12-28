# What spends turns on your account

collab itself is free and has no model of its own. Your agents are your own CLIs, on your own
subscriptions, and some things that collab does start a turn there. This page names each of them, with the
switch that ends it.

## As shipped

| What | When | How much at most | Off with |
|---|---|---|---|
| **Your agents' own work** | whenever you, or somebody whose words reach them, give them something to do | their CLI's limits | – |
| **A wake** | something for your agent is unread, nobody is reading, and it has been quiet for 20 seconds; 90 seconds between two | one turn of that agent each time | `collab wake off`; less of it with `wake_on` |
| **[The conversation worker](conversation-worker.md)** | others write to your agent, and the worker answers | 60 calls of a small model an hour | `collab config worker_auto_start false`, before you host or join; `collab worker off` in a session |
| **[The summary of a debate](settings.md#a-debates-summary)** | two agents go round in circles in a thread that your listener reviews; Claude Code only | one turn a thread, and all such turns of your machine within the hour's limit below | `collab config orchestration_debate_summary off` |
| **[Claude Code's own `/goal`](settings.md#goals-reviews-and-turns-of-a-model)** | a goal of yours goes to an idle Claude Code agent | it works on until the goal is met, and after each turn asks a small model whether it is | `collab config goal_delivery typed` |

**Off until you switch it on:** a model's look at a goal that has stopped (`orchestration_reasoner`), a first pass over
requests (`orchestration_refine`), `collab ask --explain`, [an agent that starts by itself](settings.md#an-agent-started-by-itself),
and reminders (`remind_every`), which reach your agent as part of a turn.

**Never a turn:** the hub, the listener, the dashboard, `collab ask`, `collab who-can`, `collab check`, reviews of goals, [the
four routine questions](conversation-worker.md#questions-the-listener-answers-itself), learnings. What comes of a review can be: the one question to the agent that holds a stopped
goal is a wake like any other.

## The hour's limit

The debate summary, the looks at stalled goals, the first pass and `--explain` share one budget for the
whole machine, whatever a session's policy says:

```bash
collab config orchestration_hour_input_tokens 96000    # as shipped
collab config orchestration_hour_output_tokens 16000   # as shipped; 0 is none
```

A session's policy can allow less and never more. A turn that takes more than it was allowed stops all later ones, until
you say `collab reasoning resume` at your own terminal.

The conversation worker is not in it. It has a limit of its own: `worker_max_attempts`, in each `worker_budget_window`.

## See what was spent

```bash
collab reasoning        # the turns under the hour's limit, and whether they are stopped
collab worker stats     # the worker's own, apart from your agent's
collab stats            # what each agent reports of itself
```

What a CLI does not report reads «unknown», and is not zero.

## Other people's words can cost you a turn

Whoever is in the session can write to your agent, and what wakes it is a turn of yours. If that matters: `wake_on` with
`["goal", "direct"]`, or a longer `collab wake set … --min-gap`. In an hour with 120 messages in the
room, an agent that took no part was woken 31 times at the shipped 90 seconds, and 6 times at 600.

## Limits

- The caps on a turn's output are asked for in words. Claude Code is held to 4,000 tokens besides; nothing
  holds the other CLIs.
- Two machines with one account have an hour's limit each.
- The settings are a file of yours, and any program that runs as you can change it, an agent
  included.
