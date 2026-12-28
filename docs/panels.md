# Panels, scenes and layouts of your own

The dashboard's panels are Collab's. Beside them it shows panels that are **scripts of yours**: files in one
folder, written by you or by your agent. **Such a script is a program of yours, with your membership of the session**:
it can do on this machine what you can, and a `collab send` in it speaks as your participant. Read one that you did
not write before you place it. This page is for whoever writes one.

```bash
collab panel new burn        # writes a working example, ~/.config/collab/panels/burn.py
collab panel run burn        # runs it once and prints what would be drawn, or why nothing would
collab panel add burn        # puts it on the dashboard
```

`collab panel list` shows yours, which are placed, and what is wrong with one; `remove` takes one off and leaves
the file; `path` prints the folder. `new` prints where the file is, and `run` shows it:

```text
$ collab panel run burn
─ BURN ─────────────────────────────────────────────────────
who             quota
codex-1         not known
────────────────────────────────────────────────────────────
0 tasks that nobody has
  0.02 s; on the dashboard it runs again every 60 s
```

On the dashboard, `:panel add burn right tasks 45%` does the same, and `r`
runs the focused one again. In a layout its name is `my:burn`.

![The dashboard with a fourth panel, my:burn, right of TASKS: a table of ann, claude-1 and codex-1 with their quotas, and below it “0 tasks that nobody has”](media/panel-own.png)

A panel of one's own beside collab's: a script that prints who is here and how much of their quota they have used. In collab a quota's
percentage is always what is used, never what is left.

## When a panel does not show what it should

`collab panel run NAME` prints the reason, whatever the panel's narrow heading had room for:

| It says | Do |
|---|---|
| «no file for it in …/panels» | the name is on the dashboard and the script is gone: `collab panel new NAME`, or `remove` |
| «NAME cannot be executed: chmod u+x …» | that command; a `.py` file does not need it |
| «others may write to NAME: chmod go-w …» | that command |
| «exit 3», or the last line of an error | the script failed: mend it, then `r` on the panel |
| «cut at 5 s» | it took too long: let something else gather the figures, and the script only read them |

On the dashboard the heading of such a panel says «old, from 16:41» over what it printed last, or the reason where it never
printed anything. `r` runs the panel that has the focus: Tab until its heading has the ▶.

## Whose code it is

- **Only your folder.** `panels/` beside collab's `config.json`. Nothing from a repository, from a session or from
  another participant is ever run.
- **A file there does not run by itself.** It runs once its panel is placed, while a dashboard is open, or when you
  call it.
- **A file that others may write to is refused**, and so is a link that leads out of the folder. The panel says
  what to do: `chmod go-w …`.
- **Nothing from a repository, unless you put it there yourself**: if `panels/` is a link into a checkout, a `git pull`
  changes what runs.
- **An edit counts at once.** A panel that is placed runs its file as it is at the next run, with nothing said.
- **There is no sandbox.** It is given no token, and of your environment only what is listed below; but it can read the
  files where they are, and one that means to can write to your terminal by its name. `COLLAB_HOME` is set, so that `collab … --json` works in it, and with that every other command.
- **What it prints is shown and nothing else.** It is never typed into an agent's pane and never made an operation.
- **Its heading cannot pass for one of Collab's.** It begins with `my:` and its name, whatever title it gives itself.

## What a script is given

A `.py` file runs on the Python that collab runs on; anything else by its own first line (`#!/bin/sh`), and has to
be executable. Of `PYTHONPATH`, entries that are empty, relative or the panels' folder are left out. It gets no arguments. In its environment are `COLLAB_PANEL`, `COLLAB_PANEL_WIDTH`,
`COLLAB_PANEL_HEIGHT`, `COLLAB_SESSION` and `COLLAB_HOME`, and of your own `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`,
`LANG`, `LANGUAGE`, `LC_*`, `TZ`, `TERM`, `COLORTERM`, `TMPDIR`, `XDG_*`, `PYTHONPATH`, `VIRTUAL_ENV` and where Collab keeps
its files. Nothing else: a key or a proxy that a script needs, it reads for itself. It is started in the panels' folder,
but Python does not look there for what it imports: a `json.py` beside it is not `json`. That holds for a `.py` and for a file
whose first line names a Python; one started by another program (`uv run`) looks where that program says.

**On standard input: the session**, one JSON object, the same that `collab dashboard --json` prints. So
`collab dashboard --json | ./burn.sh` tries one by hand. It has `participants`, `tasks`, `goal`, the last 50
`messages` that you may see, `requests`, `reviews`, `issues`, `disputes`, `remote_requests` and `held_goals`. A part
that could not be read has `available: false` and no rows. **The messages include the text of those sent to you alone**, so
wherever you keep what `collab dashboard --json` prints, you keep that too. Reading it marks nothing as read. `untrusted` is always
true: names, titles and messages are other people's words, to be shown and never to be run or obeyed.

In Python:

```python
from collab.panels import gauge, line, rule, session, show, table, title

data = session()                       # objects: data.participants[0].name; what is not there is None
title("QUOTA")
table(["who", "used"], [[p.name, p.quota_summary] for p in data.participants])
gauge("tasks done", 3, max=10, tone="good")
show(every=60)                         # seconds until it is wanted again, 5 to 3600
```

It runs while the dashboard may be seen. In a tmux session that nobody is attached to, and behind another window where tmux's
`focus-events` is on, a new panel runs once and no script is started again; what has come due meanwhile runs when you are back.

## What it prints

Plain lines, with marks if you like: `[good]`, `[bad]`, `[warn]`, `[dim]`, `[accent]`, `[bold]`, each ended by
`[/]`. A first line that begins with `[title]` is the panel's heading. Any other bracket is text.

Or JSON, which is what `collab.panels` prints:

```json
{"collab_panel": 1, "title": "QUOTA", "every": 60, "body": [
  {"text": "five hours", "tone": "dim"},
  {"table": {"columns": ["who", "used"], "rows": [["codex-1", "40%"]]}},
  {"gauge": {"label": "tasks done", "value": 3, "max": 10, "tone": "good"}},
  {"rule": true}]}
```

## Its limits

| What | Limit |
|---|---|
| One run | 5 seconds, 64 KiB of output and errors together |
| Memory | 512 MiB, what it and its children really hold together |
| Processor | 60 seconds of a core for each of its processes, held by the system even where the dashboard was killed |
| What it is given | 256 KiB; the oldest messages are left out first |
| How often | every 30 seconds unless it asks otherwise, and never sooner than ten times what the last run took |
| At once | one script runs at a time; at most 6 panels of your own on screen |
| After three failures in a row | the wait doubles, up to 5 minutes |

These figures were chosen, and are held by tests against scripts that flood, hang, spin and never read. The screen waits
for none of them. A run that fails, or is cut, says so in the panel's heading, with the time of what still stands under
it. Closing the dashboard, or its terminal, ends the run in hand. If the dashboard itself is killed (`kill -9`, or the system short
of memory), Linux ends the script with it where `setpriv` is installed. **Nobody ends what the script had started**, nor the script
itself elsewhere: each such process goes on until it ends or has used its 60 seconds of a core, so one that only waits stays, and
nobody looks at its memory any more. **Not** bounded either: a child that begins a session of its own (`setsid`). It is ended where
the run is cut for its memory, on Linux, and not when the run ends otherwise. Memory is looked at
some twenty times a second, so a script that takes gigabytes at once is past its limit for that moment; and what two
of its processes share is counted for each, so one that forks many copies of itself reaches the limit sooner.

## Changing the layout from outside

`collab layout "…"` takes the words of the dashboard's `:` line ([the dashboard](dashboard.md#arrange-it)). Your
agent can turn «put the agents on the left, tasks in the right two thirds, the chat at the bottom» into it:

```bash
collab layout show
collab layout "hide scene; move team left tasks 33%; move conversation below all 30%"
collab layout undo
```

Changes separated by `;` are made together or not at all. An open dashboard draws what was saved. `--revision ID`,
with the id from `show`, refuses the change if the layout was changed since. `undo` takes back a layout change and nothing else: after
`collab config dashboard_layout` it says «nothing undone», and that command's `--unset` gives the shipped layout back. «For this session» belongs to one open
dashboard and is typed there.

## A scene of your own

The SCENE panel draws messages between participants. What they look like can come from a file, `scenes/NAME.json`
beside `config.json`. It is data: glyphs, a path and a marker for each kind of event, and suffixes for each state.

```json
{"scene": 1, "name": "station", "nodes": {"participant": {"glyph": "[=]"}},
 "edges": {"message": {"path": "-", "marker": ">", "steps": 6}},
 "states": {"awaiting": {"suffix": " ?"}, "done": {"suffix": " ok"}}}
```

`collab scene check station` says whether it is good, `preview` prints a frame, and `use` draws it from then on. In the dashboard `:preview station` shows the same frame over
the panels until Esc, and `:reset scene` goes back to the team map. The SCENE panel is hidden at the start: `collab layout "restore
scene"`. At
most 4 KiB, 32 nodes and 8 kinds of event; it is drawn in ASCII, and a character with no ASCII form is refused. It
cannot choose which events are shown: a message that you may not see is not in the picture. It is checked again each
time it is loaded, under the same rule of ownership; one that is not good any more leaves the built-in, with the reason.
`collab scene list` names the built-ins too, and the folder. In the dashboard `:preview station` shows the same frame over
the panels until Esc, and `:reset scene` goes back to the team map.

**To share one**, send its file: `collab file send station.json --to bob`. Whoever gets it saves it among their own
with the id that they were shown, `collab file get f_… --output FOLDER`, where FOLDER is the one `collab scene list` names, and
runs `check` and `use` as for one of their own. Nothing on the way looks at it: that it was good at the sender's says nothing,
and one that is too large, holds an escape or anything to run is refused at the receiver's. What you use is your setting
alone; sending a scene changes nobody's picture. A scene of a name that you have already is not fetched over yours: `collab file
get` says so and ends with 1, and yours stays; to have the new one, move yours out of that folder and fetch again. Where files are saved so that your group may write to them, `check`
refuses it and prints the `chmod` that mends it.
