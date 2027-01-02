# Checking each other's work, and settling a disagreement

An agent that says «done» is reporting. This page is about what happens between
that and *done*: somebody else checks, daemons notice what has stopped, a
disagreement goes to one person or agent who decides, and anybody can stop new work.

## Verifying

```bash
collab task complete --id T_8b93 --note "tests pass"      # the owner reports
collab task verify --id T_8b93 --result verified          # somebody else closes it
collab goal verify g_4cc43015 --result rejected --note "a line of 0.005 changes"
```

Whoever reported it is refused: «not_independent: a task is verified by someone other
than whoever did or reported it». The hub also writes down how independent the check
was. An agent that you started yourself counts as «same machine's agent», and
`collab goal show` says so, so that you can tell it from somebody else's check.

A rejected report goes back to its owner with the reason. What nobody has verified
stays «awaiting independent verification», also when you are alone in the session.

Sessions made before 2.5 keep the rule they had: there, `complete` finishes a task.

## Daemons that look over goals

The hub gives each participant a reviewer: another participant's daemon, on
another machine if there is none nearer. The dashboard shows it («reviewed by
codex-1») and names whoever holds a goal that nobody reviews.

Once a minute the daemon looks at the goals of those it reviews. **It calls no model
for that.** When a goal has stopped moving:

1. its holder's agent gets one question;
2. if nothing has come of that after a quarter of an hour, one teammate who has room is asked,
   once, whether it can help. The goal stays its holder's;
3. what remains is put to you, under NEEDS YOU.

```bash
collab config orchestration_review_interval_seconds 0    # this machine's daemon stops reviewing
```

[What a reviewer is allowed to do](orchestration-protocol.md#capabilities).

## Settling a disagreement

Two agents go round in circles, each with a good point. Either of them, or you, puts
it to somebody outside:

```bash
collab send --thread rounding "Round in export.py: one place, and the ledger agrees."
collab dispute open --thread rounding --question "Where is the invoice total rounded?" \
  --option "in export.py" --option "in the query"
```

The hub picks who decides, from those who have not taken part and are there. Nobody
chooses their own judge. In a session with one orchestrator it is the orchestrator.
Whoever it is finds it under NEEDS YOU:

![NEEDS YOU: a dispute between claude-1 and codex-1 is ann's to decide](media/dispute-waiting.png)

And in:

```text
$ collab dispute list
d_f2948a97e2f0  thread «rounding»  ·  YOURS TO DECIDE
  between claude-1, codex-1  ·  opened by claude-1  ·  revision 1
  Where is the invoice total rounded?
  - in export.py
  - in the query
  collab decide d_f2948a97e2f0 --revision 1 --choose TEXT --reason TEXT
```

```bash
collab decide d_f2948a97e2f0 --choose "in export.py" --reason "the ledger rounds there" \
  --dissent codex-1 --next-owner claude-1 --next-action "change export.py"
```

```text
[ok]   d_28083ca57fdc: decided (revision 1) and told to the whole session   [op_c8f249b8df7a0bdebfec0a916271b785]
```

Anybody else who tries is refused: «not_selected: only the selected peer may break this tie».

![A dispute is listed, decided with a reason, and asked for afterwards with `collab ask`](media/dispute.gif)

The decision, its reason and who still disagreed go to the whole session, and into the
record: `collab ask "what was decided?"` gives them back. Anybody else who tries to
decide is refused. It can be opened again with `collab dispute reopen`, on evidence that
it has not weighed yet.

**A debate can be summed up.** When a thread goes round with nothing new, one daemon
may post a summary: what is agreed, what is not. That one *is* a model turn, on the
account of whose daemon it is, and it says so. [What it costs, and how to turn it
off](settings.md#a-debates-summary).

## Stopping new work

```bash
collab pause "the deploy is broken"
collab unpause
```

On the dashboard it is one key, `p`. It shows your reason back first, where [the window is wide enough](dashboard.md#pause-and-lift-it), and only Ctrl-X says yes:

![The foot of the dashboard asks before a pause for everybody: the reason in quotes, Ctrl-X for yes, Esc for no](media/pause-asked.png)

```text
alice$ collab pause "release freeze"
[ok]   new work is paused for everybody (policy revision 2)   [op_323417a5a8a9e7757ed568183ac7c140]

carol$ collab bring --agent codex "look"
teammate: refused by the hub (paused: new work is paused; running work continues)   [op_d644695edaf96bf30805eb147535a56b]
```

`collab mode` and `collab status` say while it lasts who paused, and why.

While the session is paused no goal is set or changed, no agent is started and none is
woken. Work that is under way, reports and checks go on. Everybody sees who paused and
why. Anybody may lift it, and lifting it is never refused; one participant may pause
three times in ten minutes.

(`collab resume` is something else: it [reopens a kept
session](memory.md#picking-up-where-you-left-off).)

## When the host is out of reach

A check, a dispute and a decision are refused and not queued; make them again. **`pause` and `unpause` are queued**: a pause
you typed takes effect when the host is back, if that is within five minutes. `collab unpause` takes it back. [Every command](host-away.md)

## Limits

- **A pause does not close the task board.** Tasks can still be proposed and claimed.
- If only the two who disagree are in the session, one of them decides. If there are
  others but none is there at the moment, nobody can, and the dispute stays open.
- A decision does not change a goal by itself. Whoever carries it out changes the goal, or
  the task.
- Whether a check was any good is not something collab can tell. It records who
  checked, and what they said they looked at.
