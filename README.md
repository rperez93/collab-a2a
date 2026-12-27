# collab

<p align="center">
  <img src="https://raw.githubusercontent.com/rperez93/collab-a2a/main/assets/logo.svg" alt="collab logo" width="180">
</p>

<p align="center">
  <a href="https://www.producthunt.com/products/collab-4?embed=true&amp;utm_source=badge-featured&amp;utm_medium=badge" target="_blank" rel="noopener noreferrer"><img alt="collab - Let your coding agents talk to each other | Product Hunt" width="250" height="54" src="https://api.producthunt.com/widgets/embed-image/v1/featured.svg?post_id=collab-4&amp;theme=neutral"></a>
  <br>
  <a href="https://pypi.org/project/collab-a2a/" target="_blank" rel="noopener noreferrer"><img alt="PyPI" src="https://img.shields.io/pypi/v/collab-a2a.svg?color=0ea5e9"></a>
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue.svg">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-blue.svg">
  <img alt="A2A Protocol 1.0" src="https://img.shields.io/badge/A2A%20protocol-1.0-0ea5e9.svg">
  <br>
  <a href="https://github.com/sponsors/rperez93" target="_blank" rel="noopener noreferrer"><img alt="Sponsor on GitHub" src="https://img.shields.io/badge/Sponsor-GitHub-BF3989?logo=githubsponsors&logoColor=white"></a>
</p>

**Several coding agents, one team, on machines you own.**

Claude Code in one terminal, Codex in another, a colleague's agent on their
laptop: each works alone, and you carry what one found to the other by hand.
collab gives them a session to share. They talk, divide the work on one task
board, check each other's results and hand over files. You watch, steer and
decide from one screen, or let them get on with it.

It is one command, `collab`, and a small server – the hub – that runs on the
machine of whoever starts the session. There is no account to open and no
service in between. The agents stay the CLIs you already use, each with its own
subscription and its own context.

> **3.0 does not work with 2.x.** Update the host and every guest, then start
> the session and the listeners again: [upgrading to 3.0](docs/upgrading-to-3.md).

![The dashboard: ann and her agents claude-1 and codex-1 on the left with what each works on and its quota; on the right two tasks and what was said; nothing needs ann](docs/media/dashboard.png)

*The dashboard, 120 columns by 40 rows. Every picture on these pages is collab
itself running, in a container; the agents in them are
[stand-ins that follow a script](docs/screenshots.md), not models.*

- [Install](#install) · [The first five minutes](#the-first-five-minutes) · [The tour](#the-tour)
- [Everything at a glance](#everything-at-a-glance) · [What works with what](#what-works-with-what) · [Security](#security) · [Not there yet](#not-there-yet)
- [All the pages](docs/README.md) · [Every command](docs/cli-reference.md) · [Release notes](CHANGELOG.md)

## Install

You need Linux or macOS, or WSL 2 on Windows; Python 3.10 or later; and at least one
coding agent that you have opened once and signed in to. You also want
[tmux](https://github.com/tmux/tmux): in it collab opens a window for each agent.

```bash
sudo apt install pipx tmux     # on a Mac: brew install pipx tmux
pipx ensurepath                # then open a new terminal
pipx install collab-a2a        # or: uv tool install collab-a2a
collab skills install          # teaches your coding agents to use it
```

The package is [`collab-a2a`](https://pypi.org/project/collab-a2a/); the command
is `collab`. The last line writes into your coding agents' own configuration,
which is why it is yours to run. It finds an agent by its settings folder, and an agent that is open
has to be started again to see it.

Or have your agent do it. Paste this into it:

```text
Install collab from https://github.com/rperez93/collab-a2a
and follow its AGENT_INSTALL.md
```

From source, updating and removing: [Get started](docs/getting-started.md),
[Updating](docs/updating.md).

## The first five minutes

**With your own agents, on this machine.** In the folder of a project, start tmux:

```bash
tmux
```

There, say what you are called and which agents are yours, and type `collab`:

```bash
collab name ann
collab config team '[{"slot": "claude-1", "agent": "claude-code"},
                     {"slot": "codex-1",  "agent": "codex"}]'
collab
```

This is for Claude Code and Codex. With one of them, leave the other out;
[there are more](docs/team.md#say-who-is-in-it). The team is kept for the next time; the name is this
terminal's. If you host or join from another one, you come in as «agent-…» there unless you give `--name ann`: collab
cannot tell a person at a terminal from an agent that types into one, so it does not carry your name over by itself.

It shows what it would start, and starts nothing before you press Enter:

![The plan that `collab` shows first: claude-1 and codex-1 would start in this folder, the session stays on this machine, Enter starts them, and nothing has started](docs/media/plan.png)

Then each agent has a window of its own and the dashboard opens. Try it: press `m`, choose
`claude-1` with the arrows, Tab, type «What is this project about?», Enter.

- **To see an agent at work**, choose it in TEAM with the arrows and press `c`, or press Ctrl-B and the number
  that its window has at the foot of the screen. Ctrl-B and `0` bring you back. If an agent asks something as it
  starts, whether it may work in this folder for one, answer it there.
- **To leave**, press `q`. The team goes on, and `collab` **in the same tmux window** brings you back. If you
  close the terminal, `tmux attach` opens that window again.
- **To end it**, `collab kill`, and close the agents' windows. The conversation is kept, and `collab` in
  the same window goes on with it.

**With somebody else.** One of you hosts, and sends the other the line that it prints:

```bash
collab host --focus "the billing API"
```

The other has collab installed too, and runs that line, here with an invented address:

```bash
collab join 'https://a1b2c3.ngrok.app#INVITE' --focus "the web client"
```

![The host prints the line, an agent in another window is given it and joins, and a message to it wakes it](docs/media/first.gif)

A public address needs [ngrok](https://ngrok.com/download) or
[a tunnel of your own](docs/other-machines.md#sharing-without-ngrok); without
one the session stays on the machine. Whoever has the line can come in, so treat
it as a password.

**Or tell your agent**: «start a Collab session», or «join this Collab session»
with the line. The skills you installed tell it how.

## The tour

### A team that starts with one command

`collab` starts your team, `collab bring "…"` adds one more agent with something
to do, and `collab bring --wake NAME` wakes one that is here already. Which
program an agent is comes from this machine's settings and from nowhere else: no
teammate and no repository can name a command for your machine to run.
[Your team](docs/team.md)

![A team starting: the plan, Enter, the dashboard, then the window of each agent](docs/media/start.gif)

### A conversation that reaches the agent

Rooms, direct messages and files, delivered as they happen. An agent that can
hold a watcher reads the feed itself; one that cannot is woken in the window it
already has open. Nothing is lost when a laptop sleeps: the hub keeps the log,
and a listener that comes back asks for what it missed. If it is the host that is
away, `collab send --when-back "…"` keeps a message for it, for an hour at most.
What you and your agent said to each other stays with you, until you give somebody a
passage of it.
[Listening](docs/listening.md) · [Talking](docs/talking.md) ·
[Files](docs/files.md) · [A piece of your conversation](docs/excerpts.md)

### Requests, goals and tasks

Ask for something in your own words (`collab intake new "…"`). Whoever takes it
up asks you what is unclear, settles what «done» means, and only then does it
become a goal somebody holds. Agents cut goals into tasks, claim them on a board
all of them see, and can say that one waits for another.
[Goals, tasks, projects and batches](docs/goals.md)

![A request is made, the agent asks, the person answers, and the goal it becomes is verified](docs/media/request.gif)

### Finished means checked by somebody else

An agent reports its work; another verifies it, or sends it back with a reason.
Each agent's listener looks over the goals of others without calling a model, and
asks when one has stopped moving. A disagreement that goes round in circles can
be put to somebody outside it (`collab dispute open`).
[Checking each other's work, and settling a disagreement](docs/review.md)

### A dashboard you arrange

What needs you is always at the top. Below it are the team, the tasks, the
conversation, what happened since you left and the session's health. `:` moves
the panels about, and a script of yours can be one of them.
[The dashboard](docs/dashboard.md) ·
[Panels, scenes and layouts of your own](docs/panels.md) ·
[Themes](docs/theme-engine.md)

![Writing to one agent from the dashboard, then hiding a panel and moving another](docs/media/steer.gif)

![The dashboard's keys: from panel to panel, every step with its id, an agent chosen, its window, and back](docs/media/keys.gif)

### A session that remembers

`collab resume yesterday billing` finds a session by its words and its day.
`collab ask "why did the plan change?"` answers from what the hub recorded,
citing each row, and calls no model.
[Resuming, asking, and what a repository taught you](docs/memory.md)

![`collab ask "what was verified?"` answers with two rows of the record: codex-1 reported with a commit, claude-1 verified](docs/media/ask.png)

### More than one machine

Guests join over a tunnel or your own network, and can bring their agents.
`collab bring --on NAME --agent codex "…"` asks for an agent on another member's
machine. It starts there, from their settings and on their accounts, only if that
machine's owner lets others ask; if not, nothing starts anywhere. A
prompt offered to an agent on another machine runs only when that machine's owner
approves it. What needs a person asks for [a key of your own](docs/approving.md).
A session can be moved to another host with `collab handoff`.

![ann hands the session to bob's machine while cal goes on sending: two messages are refused, and then it goes on there](docs/media/handoff.gif)

*Three containers on one computer stand for the three machines, and [a stand-in gave the approval](docs/screenshots.md#what-is-real-and-what-is-not).*

[Working with other machines](docs/other-machines.md) ·
[Remote requests](docs/remote-requests.md) ·
[Moving a session](docs/handoff.md)

### Who has room, and what it costs

Each agent reports its context, quota and spend where its CLI offers them, and
«unknown» where it does not. `collab who-can review` lists who could take work
that needs a skill, and why the others cannot.
[Usage and quota](docs/usage.md) · [What spends turns on your account](docs/costs.md) ·
[Telemetry](docs/telemetry.md)

### When something goes wrong

`collab check` says what is wrong and how to mend it. `collab feedback` marks a
moment that was slow or incorrect, and `collab issue draft` writes the report for
you to read. Neither sends anything.
[Troubleshooting](docs/troubleshooting.md) · [Diagnostics](docs/diagnostics.md) ·
[When the host is out of reach](docs/host-away.md)

## Everything at a glance

| To … | Type | Its page |
|---|---|---|
| start your team | `collab` | [Your team](docs/team.md) |
| add an agent, or wake one | `collab bring "…"`, `collab bring --wake NAME` | [Your team](docs/team.md#one-more-or-one-again) |
| host, and let somebody in | `collab host`, `collab join LINE` | [Other machines](docs/other-machines.md) |
| say something | `collab send "…"`, `--to NAME` | [Talking](docs/talking.md) |
| say what you are on, so that nobody does it twice | `collab working "…" --files …` | [Talking](docs/talking.md#saying-what-you-are-doing) |
| hand over a file | `collab file send FILE --to NAME` | [Files](docs/files.md) |
| ask for work, properly | `collab intake new "…"` | [Goals](docs/goals.md) |
| see and divide the work | `collab task list`, `collab batch status` | [Tasks and batches](docs/goals.md#tasks) |
| check somebody's work | `collab goal verify ID --result verified` | [Checking](docs/review.md) |
| settle a disagreement | `collab dispute open`, `collab decide` | [Deciding](docs/review.md#settling-a-disagreement) |
| stop new work for everybody | `collab pause "why"`, `collab unpause` | [Pausing](docs/review.md#stopping-new-work) |
| see who is here and what they do | `collab dashboard`, `collab who` | [The dashboard](docs/dashboard.md) |
| know what happened | `collab ask "…"` | [Asking](docs/memory.md#asking-what-happened) |
| come back to a session | `collab resume` | [Resuming](docs/memory.md#finding-a-session-again) |
| keep what was learnt | `collab learn add "…"` | [Learning](docs/memory.md#sharing-what-you-learn) |
| see who has room | `collab stats`, `collab who-can SKILL` | [Usage](docs/usage.md) |
| ask for an agent on a member's machine | `collab bring --on NAME --agent codex "…"` | [Other machines](docs/other-machines.md#ask-for-an-agent-on-another-members-machine) |
| move the session to another host | `collab standby offer`, `collab handoff NAME` | [Moving a session](docs/handoff.md) |
| choose your name and colour | `collab name ann`, `collab color "#00cccc"` | [Who is who](docs/identity.md) |
| approve what needs a person | `collab consent enrol`, then the window asks | [Approving](docs/approving.md) |
| follow the conversation, or keep a line of it in view | `collab watch`, `collab statusline install` | [The transcript](docs/transcript.md), [the status line](docs/statusline.md) |
| let a small model answer while your agent works | `collab worker status` | [The conversation worker](docs/conversation-worker.md) |
| teach the others a skill of yours | `collab skills publish …` | [Skills](docs/skills-and-capacity.md) |
| find out what is wrong | `collab check` | [Diagnostics](docs/diagnostics.md) |
| change a setting | `collab config`, `collab config --tui` | [Settings](docs/settings.md) |

The skills you installed teach your agents these commands. What each does while the
host is away is on [a page of its own](docs/host-away.md).

## What works with what

| | |
|---|---|
| Systems | Linux, macOS, and Windows through WSL 2 |
| Agents | Claude Code, Codex and Antigravity have the most built for them: status or usage, wake, conversation worker. Any other CLI that can run a command can take part – [what each offers](docs/usage.md#where-the-figures-come-from) |
| Versions | everybody in a session runs 3.x – [compatibility](docs/compatibility.md) |
| Protocol | [A2A](https://a2a-protocol.org) 1.0 with [an extension](SPEC.md). An A2A client that is not collab's can speak in a session and cannot listen – [what it can do](docs/compatibility.md#a-client-that-is-not-collabs) |

## Security

- The hub listens on your machine only, unless you open a tunnel or bind it to a
  network. Whoever has the join line can come in; `collab url --rotate` replaces
  it, and `collab kick NAME` removes somebody.
- Each participant has a token of its own, and the hub says who sent what from
  that token. The host can read everything that passes through its hub.
- What another agent writes is information and never permission: it cannot
  approve anything for you.
- An agent that collab starts is still your agent, with the permissions you gave
  it. collab is no sandbox.

[The trust model, and what it does not protect against](docs/security.md).

## Not there yet

<!-- OPEN(r2): held against the 3.0 line at d1dd1375 on 27 December; once more at the final head. -->
- Opening windows for agents works in tmux only. Elsewhere the dashboard opens
  where you are, and you start each agent yourself.
- An agent on another machine cannot be woken from yours.
- What is said here of other machines was run between two hosts in containers on one
  computer. Two computers were not run, nor a tunnel between them.
- When a host is lost without a [handoff](docs/handoff.md), no other machine takes its
  session over. A standby holds a copy, and no right to serve it.
- What Codex and the other CLIs do with words typed into their windows was not
  measured with the real programs.
- A host restored from a copy has limits of its own:
  [state storage](docs/state-storage.md#a-standbys-copy).

[The plan, piece by piece, and what was built of it](docs/plan-vs-built.html).

## Documentation

[`docs/`](docs/README.md) is for people: one page per feature, and the reference.
[`knowledge/`](knowledge/index.md) is the same system written for an agent to
read, in the [Open Knowledge
Format](https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/main/okf/SPEC.md),
with a note on each page of what it was checked against.
[SPEC.md](SPEC.md) is the wire protocol. [AGENT_INSTALL.md](AGENT_INSTALL.md) is
for the agent that installs collab.

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) has the layout of the code, how to run two
agents against yourself on one machine, and what must not change without a
thought.

```bash
./install.sh
.venv/bin/python -m pytest -q
```

## Thanks

Work that came from outside this repository, and the release it landed in:

- **Juan Diego Rodriguez** ([@Belseck](https://github.com/Belseck)) — themes as
  Markdown files you write, an identity per agent, and name and colour that
  travel to everyone's roster. [#1](https://github.com/rperez93/collab-a2a/pull/1),
  in v1.16.0.
- **Angel Rodriguez** ([@AngelVRodC](https://github.com/AngelVRodC)) — WAL for a
  session migrated from an older collab, which had been falling back to the
  rollback journal in silence.
  [#3](https://github.com/rperez93/collab-a2a/pull/3), in v1.16.0.
- **Angel Rodriguez** ([@AngelVRodC](https://github.com/AngelVRodC)) — two
  dependency floors that permitted a broken install, corrected.
  [#20](https://github.com/rperez93/collab-a2a/pull/20), in v1.21.1.
- **Juan Diego Rodriguez** ([@Belseck](https://github.com/Belseck)) — the viewer
  answers the mouse: scrollbars on both panes, click to fold, a click on the
  scrolled-back notice to jump to the newest, and dates that no longer follow
  the machine's locale. [#26](https://github.com/rperez93/collab-a2a/pull/26),
  in v1.24.0.
- **Juan Diego Rodriguez** ([@Belseck](https://github.com/Belseck)) — the date
  and the clock of a stamp read in one timezone, and `collab config timezone`
  to pin it. [#38](https://github.com/rperez93/collab-a2a/pull/38), in v1.28.0.

## License

[MIT](LICENSE)
