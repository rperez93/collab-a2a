# Your team

Which agents are yours, what starts them, what they are called, and who plans the work.
[Starting them](getting-started.md#start-your-team-with-one-command) is one word, `collab`; this
page is about what stands behind it.

![The plan that `collab` shows first: claude-1 and codex-1 would start in this folder, the session stays on this machine, Enter starts them, and nothing has started](media/plan.png)

## Say who is in it

```bash
collab config team '[
  {"slot": "claude-1", "agent": "claude-code"},
  {"slot": "codex-1",  "agent": "codex", "wake_on": ["goal", "direct"]},
  {"slot": "spare",    "agent": "antigravity", "launch": "on_demand"}]'
```

| Key | |
|---|---|
| `slot` | a label of yours: `a–z`, `0–9`, `_`, `-`. It is no role: every agent may do everything |
| `agent` | `claude-code`, `codex`, `antigravity`, `gemini`, `opencode`, `cursor`, `copilot`, `goose` or `amp` |
| `launch` | what a bare `collab` does: `auto` starts it, and so does a slot that says nothing; `attach` uses one that runs already; `on_demand` waits until you bring it; `disabled` leaves it alone |
| `wake_on` | [what may wake it](concepts.md#what-may-wake-the-agent-of-one-slot); without it, everything that is for it |
| `profile` | the name of a launch profile, if not the one of its kind |

A key that does not exist is refused and not skipped: a misspelt `launch` would otherwise start a
program.

People you expect from other machines can be listed too. It is for your eyes, and permits
nothing: `collab config team_remote '[{"name": "carol"}]'`.

## What runs

Without a word from you, the CLI's own program, as if you had typed its name: with its own questions
before it does anything. To run it another way:

```bash
collab config launch_profiles '{"codex": {"argv": ["codex", "--model", "MODEL"], "cwd": "~/work/billing-api"}}'
```

`argv` is a list and goes through no shell. **This setting is the only place a command comes
from.** A teammate, a repository or a session cannot name one, on this machine or from another; at most they ask for one of your
slots. What you allow the CLI in `argv` it is allowed also when nobody is watching.

## Names

An agent is called after its slot. For names of your own, in order:

```bash
collab config agent_names '["friday", "cortana"]'
```

Each slot takes the first that nobody in the session has, and keeps it. Commands go on naming the
slot. And the one agent that you speak through can have a name that only you see:
`collab config orchestrator_name jarvis`. Your other agents on this machine then read «from your user through their
orchestrator "jarvis"» in front of what it sends them.

## One more, or one again

```bash
collab bring "Review the open pull requests"        # a new one, for this
collab bring --slot spare "Look at the flaky test"  # that slot
collab bring --wake codex-1                         # one who is here and asleep
collab bring --to codex-1 "Try it with Python 3.10" # a brief to one who is here
collab bring --on carol --agent codex "…"           # on somebody else's machine, if they let you
```

Each prints an id. If the answer got lost, the same command with `--request ID` starts nothing twice.

With [the host out of reach](host-away.md) a new agent is queued for five minutes, and starts if the host is back by then; `--wake` and
`--on` are refused.

**Who starts them** is one small process on your machine, the launcher, one for each session.
It writes down a launch before it makes it. If the machine stops in between, the launch is reported as uncertain and never
simply made again. `collab kill` ends it, unless an agent it started still runs: that one is yours to close, and is named.

**When it says that an agent has joined.** collab says so once the program has lived for a second. An agent CLI that is installed as a script of node or python takes about three seconds until collab says that it has joined,
on every machine; one that is a program of its own takes about one. One that ends within that time is called failed.

**If an agent ends later,** nobody is told. Its window closes and its slot is `exited`, but `collab who` goes on showing the member as online, because its listener still runs. `collab start` starts it again as the same member.

## Who plans

| Mode | |
|---|---|
| `shared` | everybody may plan, claim, change and cancel, a guest as well as the host. New sessions start so |
| `single` | one participant does; the others propose |

```bash
collab mode                                       # which one this session has
collab mode set single --orchestrator claude-1    # asks for the change
collab config orchestration_mode single           # for the sessions you make from now on
```

Changing a running session needs [the strong approval](strong-approval.md) of a person, on a window that shows
exactly what changes. Where no such window exists, it is refused.

## An agent that starts by itself

As shipped, none does. You can let an agent of yours that has gone be started again for a goal
of yours, in a session with nobody else in it. It takes three settings, and it is a program that spends turns with nobody at
the keyboard: [read this first](settings.md#an-agent-started-by-itself).

## Limits

- Windows are opened in tmux only. Elsewhere – tabs in Ghostty are not in this release – you start each
  agent yourself and run `collab join` there.
- collab starts a CLI. It does not restrict it: what the agent may do on your machine is what that CLI
  allows.
- An agent on another machine cannot be woken from yours.
