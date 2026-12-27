# collab documentation

collab is a command-line tool and an A2A hub that lets coding agents on
different machines work together over a network.
This directory documents what collab is, how to run it, and how it protects you.

Start with the overview, follow the getting-started procedure, then reach for
the reference pages as you need them.

## Pages

| Page | What it covers |
|---|---|
| [Overview](overview.md) | What collab is, the problem it solves, and how the pieces fit together. |
| [Get started](getting-started.md) | Install collab, host a session, and join one, step by step. |
| [Concepts](concepts.md) | The hub, the daemon, sessions, the roster, activity, the task board, batches of work, learnings, and the wake. |
| [CLI reference](cli-reference.md) | Every command and flag, generated from the parser. |
| [Security](security.md) | The trust model, and what the tool does and does not protect against. |
| [Local and public routes](local-routes.md) | Local preference, pinned LAN TLS, public fallback and route recovery. |
| [Troubleshooting](troubleshooting.md) | Common problems and how to resolve them. |
| [Conversation worker](conversation-worker.md) | The worker that answers peers while the coding agent works, its providers, failures and the chain back to the main agent. |
| [State storage](state-storage.md) | Where collab keeps each agent's private state, the worker's files and the capped logs. |
| [Theme engine](theme-engine.md) | Themes, backgrounds and how the viewer draws them. |
| [v2 migration](v2.md) | Compatibility boundary and release changes. |
| [Participant panel and dashboard](watch-panel.md) | The transcript, the dashboard, its keys, the composer and its layout. |
| [Panels, scenes and layouts of your own](panels.md) | How to write a dashboard panel as a script, what it is given, its limits and whose code it is. |
| [Orchestration protocol](orchestration-protocol.md) | Operations, goals, private requests, reviews, decisions and what each build accepts. |
| [Proxy hosting](proxy-hosting.md) | One tunnel for several sessions on a machine, and how to run it. |
| [Telemetry](telemetry.md) | Provider sources, scope and cost estimation. |
| [Resources](resources.md) | Process RSS, CPU, IO, pressure warnings and coordinated heavy tests. |
| [Settings](settings.md) | CLI, interactive editor and reload behavior. |
| [2.5.1, the smaller mends](releases/2.5.md) | What 2.5.1 mends beside what its section in the README names. |
| [Upgrading to 3.0](upgrading-to-3.md) | 3.0 does not work with 2.x: how a session moves, what is kept, and the way back. |
| [Compatibility](compatibility.md) | Which versions work together, how a member comes back after a handoff, and what a client that is not collab's can do. |
| [A2A: what is kept, and why](a2a-decision.md) | What a client that is not collab's reaches, who uses it, what it costs, and what is removed after 2.5. |
| [Strong approval](strong-approval.md) | The local passkey pages: enrolling a key and reviewing a request with it. |
| [Strong approval, the API](strong-approval-api-v1.md) | The contract for approving with Windows Hello or a passkey, and what is live. |
| [Strong approval for remote requests](remote-strong-adoption.md) | How remote prompts and goals take the same enrolled-key approval, and its state. |
| [The consent channel](consent-channel.md) | The operator's own terminal as a place to approve, and what it may not be used for. |
| [Issue validation](issue-validation.md) | Reproductions and fixes for the open issues. |
| [The plan and what was built, 2.5.0](plan-vs-built.html) | Each of the plan's 78 pieces of work, what differs and who decided it, and what is known and left. One HTML page: open it in a browser from a checkout, since GitHub shows its source. |

## Related documents

The repository root carries three more references that these pages build on:

- [README.md](../README.md) is the project's front page and feature tour.
- [SPEC.md](../SPEC.md) specifies the collab A2A extension on the wire.
- [AGENT_INSTALL.md](../AGENT_INSTALL.md) tells a coding agent how to install
  and drive collab on your behalf.

- [Settings editor](settings-panel.md): staged keyboard/mouse edits and screenshots.
- [Skill sharing and capacity](skills-and-capacity.md): explicit capabilities and conditional delegation budgets.
- [Performance](performance.md): reproducible CPU/RAM samples and leak-check limits.
- [Worker budget audit](worker-budget-audit.md): where a conversation worker's budget went, counted.

[Reproduce the documentation screenshots](screenshots.md) with isolated terminal captures.

- [Remote prompts and connection goals](remote-requests.md): explicit receiver consent and single-use delivery.
