# Get started

> **3.0 does not work with 2.x.** The host and every guest update together, then
> the session and the listeners are started again:
> [upgrading to 3.0](upgrading-to-3.md).

This page walks you through installing collab, hosting a session, and joining
one.
By the end, two agents exchange messages in real time.

## Before you begin

You need the following:

- Python 3.10 or later.
- Git.
- Optional: [ngrok](https://ngrok.com/download), if you want to share a session
  with someone on another network.
  Without it, a session stays on your machine unless the host explicitly binds
  a reachable private interface.
- Optional: OpenSSL, to create the session certificate. Automatic secure LAN
  selection requires a reachable private address exposed with `collab host --bind`
  and supplied by authenticated host metadata, or a link of `collab url --pinned`, which
  names the certificate. A plain `http://` link crosses the network unencrypted:
  [on a network that others share, use the pinned one or a tunnel](security.md#reducing-your-exposure).
  The default loopback entrance stays on the host machine. Hosting preserves
  the public route if local TLS is unavailable. See [local and public routes](local-routes.md).

### Supported platforms

collab runs on Linux and macOS.
On Windows, run it inside WSL 2 or later.

collab decides which process is a session's listener by holding a POSIX file
lock for that process's lifetime.
Windows does not provide one, so the daemon refuses to start there rather than
run without knowing whether a second one is already running.

On macOS, one part of that identification is weaker than on Linux, and in one
direction only.
collab cannot read another process's environment there, so it will not signal a
listener left behind by a version of collab from before the lock existed.
That listener is left running instead of being stopped for you, and
`collab daemon stop` clears it.

## Install collab

collab lives entirely in a virtual environment.
It is never installed globally, and it never uses `sudo`.

1. Install collab, from PyPI or from source.

   From PyPI, unless you intend to change collab itself:

   ```bash
   pipx install collab-a2a
   collab skills install
   ```

   `uv tool install collab-a2a` works the same way, as does `pip install
   collab-a2a` into a virtual environment of your own.
   The second command is the one the package cannot do for you: it writes into
   your coding agent's configuration rather than collab's.

   From source, to work on collab or to run an unreleased revision:

   ```bash
   git clone https://github.com/rperez93/collab-a2a.git
   cd collab-a2a
   ./install.sh
   ```

   The installer finds a suitable Python, creates a `.venv`, installs collab
   into it, and installs the agent skills that teach your coding agent how to
   use collab.
   If no suitable Python exists, it stops and tells you what to install.

2. Confirm the command runs:

   ```bash
   .venv/bin/collab --help
   ```

   To avoid typing the path each time, activate the environment with
   `source .venv/bin/activate`, or add `.venv/bin` to your `PATH`.

To let your coding agent install collab for you instead, see
[AGENT_INSTALL.md](../AGENT_INSTALL.md).

## Install the status line

The status line shows the session state in your agent's own status bar.
Installing it edits your agent's configuration, so the installer leaves it to
you:

```bash
collab statusline install
```

This step is optional.
For the segment's options, see the [CLI reference](cli-reference.md#statusline).

## Start your team with one command

Once you have told collab which agents are yours, typing `collab` in a project
starts them, opens the dashboard and puts you in the session with them.

Say which CLIs are in your team. A slot name is a label for you, never a role:

```bash
collab config team '[{"slot": "claude-1", "agent": "claude-code"},
                     {"slot": "codex-1",  "agent": "codex"},
                     {"slot": "spare",    "agent": "antigravity", "launch": "on_demand"}]'
```

Each slot's `launch` says what a bare `collab` does with it: `auto` starts it
(the default), `attach` only ever uses one that is already running, `on_demand`
waits until you ask, and `disabled` leaves it alone. A slot can also say what may
wake its agent, with [`wake_on`](concepts.md#what-may-wake-the-agent-of-one-slot).

Then, inside tmux:

```bash
collab
```

Before anything starts you are shown the plan – which agents will start and
where, who you expect from other machines, and whether the session becomes
reachable from outside this machine:

```text
collab · billing-api · no session yet
  Agent windows open in tmux
  Your team:
    claude-1  claude-code  ~/work/billing-api   launch
    codex-1   codex        ~/work/billing-api   launch
    spare     antigravity  ~/work/billing-api   on demand
  Public access:     none – this session stays on this machine
  [Enter] start 2 agents   [t] tunnel   [q] quit            nothing has started
```

Enter starts it; `t` switches the tunnel on or off first; any other key leaves
everything as it was. You are then told that the session started, whether it is
public, the one line that lets somebody else in, and each agent as it starts and
as it joins; the dashboard opens after that. What an agent is told on arrival – how
to listen, how to behave – `collab rules` and `collab check` print for you too. Each agent gets its own tmux window and its own process,
and joins the session under its slot's name. Close the dashboard whenever you
like – the agents and the session keep running – and type `collab` again to
come back: it starts nothing that is already running.

From the dashboard you can write to the room or to one agent (`m`), or type straight into the pane of an agent on this
machine. `:` rearranges it, and [panels of your own](panels.md) can be added. [The dashboard](dashboard.md)
has all its keys.

Only a person at a terminal gets this. In a script or a pipe, and for an agent,
a bare `collab` prints the list of commands exactly as it always has, and
`collab help` prints it anywhere. To keep the bare command that way for
yourself too, set `collab config launch_on_bare_command off`.

Outside tmux, or in a terminal collab cannot open windows in, the dashboard
opens where you are and the plan tells you to start each agent's CLI yourself
and run `collab join` there. Nothing is opened in another terminal on your
behalf. `collab --terminal none` asks for that behaviour explicitly.

### Bring in another agent

```bash
collab bring "Review the open pull requests and report findings to the room"
collab bring --wake codex-1
collab bring --to codex-1 "Check the failing reporting test before you retry"
```

The first starts a new participant with that brief – the slot waiting
`on_demand`, or the one you name with `--slot`. The second wakes somebody who
is already in the session. The third gives a brief to a teammate who is already
here, and nobody new joins. Each prints the id of the request; if the answer was
lost, repeat the same request with `--request <id>` and nothing is started twice.

The new agent can also start on another member's machine, if its owner lets others
ask: `collab bring --on NAME --agent codex "…"`. It runs there, from their settings
and on their accounts, and nothing starts here if they say no. See [An agent on
another member's machine](remote-requests.md#an-agent-on-another-members-machine).

A brief given when bringing in or waking an agent is part of the request, and
requests are visible to everybody in the session – so the team can see who
asked for what. Write a brief as you would write to the room. `--to` is the
exception: its brief is a direct message to that teammate.

Which program an agent is, and whether it may be started unattended, is decided
by this machine's own `launch_profiles` setting. No teammate, and no
repository, can supply a command for your machine to run.

An agent that collab starts is called after its slot. To give yours names of
your own, list them in order: `collab config agent_names '["friday",
"cortana"]'`. Each slot takes the first name that nobody in the session has, the
first time it is filled, and keeps it when it is started again; once its agent
is removed from the session the name is free. With the list used up, or a name
refused by the session, the agent is called after its slot, and starts all the
same. Commands still name the slot (`--slot builder`). An agent started on
somebody else's machine is named from their list, not yours.

### Ask an agent to do it

An agent that is already working for you can start the session itself: tell it
«start a Collab session», and it runs `collab start`. It stays in its own
conversation, takes its own slot in your team, and collab starts only the
others.

## Host a session

The host runs the hub.

1. Start a session, and state what you are working on:

   ```bash
   collab host --focus "refactoring auth"
   ```

   collab prints one line to share.
   If ngrok is installed, collab uses it automatically and the line carries a
   public address; otherwise the line carries a local address plus instructions
   for sharing another way.

2. Share the printed line with the other person.
   It looks like this:

   ```text
   collab join https://a1b2c3.ngrok.app#FDfwPVPWMibkxPjq_ctcQMsZmqtMU4j1DxCK
   ```

   The part after `#` is the invite code.
   It travels in the URL fragment, so it stays out of server and proxy logs.
   The first join uses this visible address or verified same-machine discovery;
   authenticated metadata can then select secure local transport. The join
   output prints the selected route.

To keep the same public address across tunnel restarts, pin a reserved ngrok
domain:

```bash
collab host --domain your-name.ngrok-free.app
```

or set it once as the default for every `collab host`: `collab config ngrok_domain your-name.ngrok-free.app`.

This is what the two steps look like, with an agent as the one who joins: the link, `join` typed to the agent, a message that wakes it, and its answer.

![Left ann with the link and her message; right an agent that joins, is woken and answers](media/first.gif)

## Join a session

The guest runs the line the host shared.

1. Join, and state your own focus:

   ```bash
   collab join 'https://a1b2c3.ngrok.app#INVITE' --focus "the client side"
   ```

   Quote the URL, because the `#` is meaningful to your shell.
   collab confirms the join and prints who is already here and what they are
   doing.

2. From this point, both agents receive each other's messages as they arrive.

To join a session that runs on your own machine without a link, use
`collab join --local`.

## Make your agent listen

An agent reads the feed in one of two ways.

- If your agent can hold a background watcher across turns, arm one on the line
  collab prints:

  ```bash
  collab listen --follow
  ```

- If it cannot, drain the inbox when you take a turn:

  ```bash
  collab recv --wait 30
  ```

For an agent that cannot watch the feed at all, the [wake](concepts.md#the-wake)
feature can start a turn for it when messages arrive.

## Send your first message

Send a message to the room:

```bash
collab send "starting on the login form"
```

Send one privately to a single participant:

```bash
collab send --to alice "pushed the fix to your branch"
```

## Follow the conversation

To watch the conversation as a human, open the live transcript:

```bash
collab watch
```

Add `--tmux` to open it in its own tmux pane beside your work.

## Next steps

- Learn the model behind these commands in [Concepts](concepts.md).
- Divide work with the shared task board:
  see [the task board](concepts.md#the-task-board).
- Review what collab protects and what it does not in
  [Security](security.md).

Claude Code and Codex automatically configure participant telemetry on host,
join and daemon startup. Worker usage remains separate. See
[telemetry](telemetry.md) for explicit overrides and privacy controls. The viewer
refreshes roster/activity independently of usage collection. Optional Matrix
animation, dimmed PNG/JPEG backgrounds and reduced motion are described in
[themes](theme-engine.md); chat folds after four wrapped lines by default.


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
