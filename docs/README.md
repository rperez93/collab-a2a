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
| [Participant panel](watch-panel.md) | Keyboard/mouse disclosure and screenshots. |
| [Orchestration protocol](orchestration-protocol.md) | Operations, goals, private requests, reviews, decisions and what each build accepts. |
| [Proxy hosting](proxy-hosting.md) | One tunnel for several sessions on a machine, and how to run it. |
| [Telemetry](telemetry.md) | Provider sources, scope and cost estimation. |
| [Resources](resources.md) | Process RSS, CPU, IO, pressure warnings and coordinated heavy tests. |
| [Settings](settings.md) | CLI, interactive editor and reload behavior. |
| [Issue validation](issue-validation.md) | Reproductions and fixes for the open issues. |

## Related documents

The repository root carries three more references that these pages build on:

- [README.md](../README.md) is the project's front page and feature tour.
- [SPEC.md](../SPEC.md) specifies the collab A2A extension on the wire.
- [AGENT_INSTALL.md](../AGENT_INSTALL.md) tells a coding agent how to install
  and drive collab on your behalf.

- [Settings editor](settings-panel.md): staged keyboard/mouse edits and screenshots.
- [Skill sharing and capacity](skills-and-capacity.md): explicit capabilities and conditional delegation budgets.
- [Performance](performance.md): reproducible CPU/RAM samples and leak-check limits.

[Reproduce the documentation screenshots](screenshots.md) with isolated terminal captures.

- [Remote prompts and connection goals](remote-requests.md): explicit receiver consent and single-use delivery.
