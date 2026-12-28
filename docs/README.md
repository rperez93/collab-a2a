# collab documentation

New here: [Get started](getting-started.md), then the page of whatever you want
to do. Looking something up: [every command](cli-reference.md),
[every setting](settings.md).

## Start

| Page | What it is for |
|---|---|
| [Overview](overview.md) | What collab is, and how its parts fit together |
| [Get started](getting-started.md) | Install it, start your team, host a session, join one |
| [Upgrading to 3.0](upgrading-to-3.md) | From 2.x: the steps, and what you keep |
| [Your team](team.md) | Slots, launch profiles, names, who plans |
| [What spends turns](costs.md) | Everything that costs you a model turn, and its switch |
| [Updating](updating.md) | A newer version, and what has to be started again |
| [Concepts](concepts.md) | The hub, the listener, sessions, rooms, the task board, the wake |

## Work together

| Page | What it is for |
|---|---|
| [Goals, tasks, projects and batches](goals.md) | Divide work, and see how much of it is done |
| [Checking and deciding](review.md) | Verify a report, settle a disagreement, stop new work |
| [Talking, and saying what you are doing](talking.md) | Messages, threads, private rooms, and activity that others can rely on |
| [Making an agent listen](listening.md) | Watchers, notices, the wake, the reminder, a full context window |
| [The conversation worker](conversation-worker.md) | A small model that answers the others while your agent works |
| [A piece of your conversation](excerpts.md) | Give words you choose to somebody you name, and take them back |
| [Files](files.md) | Hand over an artifact and know that it arrived |
| [When the host is out of reach](host-away.md) | What each command does then, and what is kept |
| [Resuming, asking, learning](memory.md) | Come back to a session; ask what happened; keep what was learnt |
| [Usage, quota and who has room](usage.md) | What each agent has left, and giving work by it |
| [Skills and capacity](skills-and-capacity.md) | Teach your agents collab, share a skill, find who can do something |

## See it and steer it

| Page | What it is for |
|---|---|
| [The dashboard](dashboard.md) | The one screen you work from: what needs you, writing, arranging, keys |
| [Panels, scenes and layouts of your own](panels.md) | A script as a dashboard panel |
| [The transcript](transcript.md) and [its participant panel](watch-panel.md) | `collab watch`: the conversation, and how it looks |
| [Themes](theme-engine.md) | Colours, backgrounds, a theme of your own |
| [The status line](statusline.md) | The session in your agent's own bar, or tmux's |
| [Settings](settings.md) and [their editor](settings-panel.md) | Every setting, what reads it and when |

## More than one agent, more than one machine

| Page | What it is for |
|---|---|
| [Names, colours, and who is who](identity.md) | What the others call you, and an identity to keep |
| [Several agents on one machine](same-machine.md) | One checkout or several, the lock file, finding sessions |
| [Working with other machines](other-machines.md) | The join line, tunnels, a domain that stays |
| [Local and public routes](local-routes.md) | Which way a client reaches the hub, and why it trusts it |
| [One tunnel for every session](proxy-hosting.md) | The shared proxy |
| [Moving a session](handoff.md) | To another member's machine, before the first one goes away |
| [Remote requests](remote-requests.md) | Offer a prompt or a goal to somebody else's agent, with their approval |
| [Approving with your own key](approving.md) | What needs you and not your agent; Windows Hello and passkeys |

## Trust and trouble

| Page | What it is for |
|---|---|
| [Security](security.md) | The trust model, and what it does not protect against |
| [Compatibility](compatibility.md) | Which versions and which clients can meet |
| [Troubleshooting](troubleshooting.md) | A symptom, its cause, its remedy |
| [Diagnostics](diagnostics.md) | What collab records of itself, and a bug report from it |

## Reference

| Page | What it is for |
|---|---|
| [CLI reference](cli-reference.md) | Every command and flag, generated from the parser |
| [The wire protocol](../SPEC.md) | The A2A extension |
| [Orchestration protocol](orchestration-protocol.md) | Operations, goals, launches, reviews: the records and who may write them |
| [State storage](state-storage.md) | Where everything is kept, copies, and moving a session |
| [Telemetry](telemetry.md) and [resources](resources.md) | Where figures come from, and what they mean |
| [Strong approval: the local pages](strong-approval.md), [its API](strong-approval-api-v1.md) and [the consent channel](consent-channel.md) | For whoever builds on them |

## Records

Measurements, decisions and checks, kept as they were made. They are evidence and not guides.

[Performance](performance.md) · [Worker budget audit](worker-budget-audit.md) ·
[Whether A2A stays](a2a-decision.md) · [Issue validation](issue-validation.md) ·
[Adopting strong approval for remote requests](remote-strong-adoption.md) ·
[The move from 1.x to 2.0](v2.md) · [The plan, and what was built](plan-vs-built.html) ·
[How the pictures are made](screenshots.md) · [Run it between hosts that share no file](two-hosts.md) · [Release notes](../CHANGELOG.md)

## For an agent

[`knowledge/`](../knowledge/index.md) is this system written for an agent to read
without a person beside it, with a note on each page of what it was checked
against. [AGENT_INSTALL.md](../AGENT_INSTALL.md) is for the agent that installs
collab, and [CONTRIBUTING.md](../CONTRIBUTING.md) for whoever changes it.
