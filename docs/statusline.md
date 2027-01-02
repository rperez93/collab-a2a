# Status line

One line in your agent's own bar, or in tmux's, that says whether you are connected, who you
are, who hosts, how many others are there and what your agent has not read yet:

```
●  collab  v3.0.1  bob → alice  +3  ✉ 2   green  — live, 3 others, 2 unread messages
◐  collab  v3.0.1  bob → alice  reconnecting…   yellow — dropped, backing off
○  collab  v3.0.1  bob → alice  offline         red    — the listener runs and gets no further, or you were removed
●  collab  v3.0.1  alice (host)  +2             the host's own view
●  collab  v3.0.1  bob → alice  +3  ↑update     a newer collab is available
●  collab  daemon v3.0.0 — collab daemon stop, then start  bob → alice  +3
●  collab  v3.0.1  bob → alice  +3  hub v3.0.0 — the host runs collab kill, then collab resume ID
```

Where there is no session it prints nothing. With the listener stopped it prints the last line for up to a minute more, and
then nothing.

## Install it

```bash
collab statusline install                      # every host found on this machine
collab statusline install --agent tmux         # just one
collab statusline install --agent antigravity  # Antigravity CLI (`--agent agy` also works)
collab statusline install --agent generic      # how to wire it into anything else
collab statusline uninstall                    # takes collab's block out again
```

It installs into **every** status line host it finds — someone running Claude
Code inside tmux wants the segment in both — and names the agents it had to
skip, with the reason:

```
$ collab statusline install
[ok]   Claude Code settings.json statusLine: updated ~/.claude/statusline-command.sh
[ok]   tmux status-right: updated ~/.tmux.conf
       Codex CLI: no status line — has no status line or plugin hook
       Gemini CLI: no status line — statusline is still a feature request
```

Then it takes effect in a new agent, and in tmux after `tmux source-file ~/.tmux.conf`.

### In tmux: type it where you started

tmux's bar belongs to no terminal, so collab cannot tell from it who you are. Type `collab statusline install --agent tmux` in the terminal
in which you started or joined, with the dashboard closed: the line it writes carries that session. For another one, type it in that one's
terminal. `collab update` leaves it as it is (`--refresh`), and so does an agent that types it. A tmux that runs already goes on with the
former line until it is started again.

![`collab statusline install --agent tmux` in the terminal where the session was started, what it answers, and the short form at the right of tmux's bar: ● ann ✉ 1](media/statusline.png)

*tmux's bar in a window of 120 columns: connected, as ann, one message unread.*

**It takes no room from your windows.** A new tmux gives its right side 40 columns. Its own clock takes 18 of them, and the title of
the pane up to 21 more: that is your machine's name, until a program in the pane sets another. In what is left stands a short form: whether you are connected, who you are, and how many messages your agent has not read, or else how many others are there.

```text
[work] 0:editor* 1:tests  2:logs  3:notes     "laptop" 18:29 27-Dec-26 ● ann ✉ 2
```

Your name gives way first, also as the number of messages grows. With a title of about a dozen letters a short name has no room any more and
the bar says «● ✉ 2», and with 21 there is nothing of the line.
`set -g status-right-length 60` in your `~/.tmux.conf` makes room for it; in a narrow window that is taken from the list of windows.

The whole line comes in a window of 160 columns or more, once you give it room: `set -g status-right-length 120` in your `~/.tmux.conf`. The
installer sets nothing of yours. Typed inside that tmux, it says which form your bar gets there; outside of one it cannot know that, and says what
tmux's own right side would leave.

### What the installer changes

It changes a settings file of yours, so it is not done for you. For Claude Code the installer edits your status line script **additively**: it
inserts a `# >>> COLLAB-STATUS-LINE` block at the top, keeps every other tool's
segment byte-for-byte, backs the file up first, and only adds `refreshInterval`
if you have not set one. If your `statusLine` is an inline command rather than a
script, it moves that command into a script verbatim and puts collab above it.
`uninstall` removes only collab's block.

Any other bar can call a command that prints one line and ends:

```bash
collab-statusline --plain           # no colour codes
collab statusline render --json     # structured, to format it yourself
```

`collab-statusline` is the light one, for a bar that is drawn several times a minute;
`collab statusline render` prints the same line with the same flags at about twice the cost. Either reads one file on this
machine and never goes to the network.

## Choose what it shows

```bash
collab config statusline_segments state,who,unread,batch
collab config statusline_segments --unset          # back to all of it
```

It takes `state` (the ● glyph), `label` (the word `collab`), `version`, `who`,
`others` (`+3`, `alone`, `reconnecting…`, `offline`), `unread`, `batch`, `activity`
([what your agent last said it is doing](talking.md#keeping-it-current), and how long ago) and `update`. Every one of them can be left out, `state` and `who` included. The
two version warnings ride `version`, because they are the same fact in the
place the number would be. It is read on every render, so a change lands on the
next prompt, and a name it does not recognise costs that segment and not the
line. The narrow fallback for a cramped terminal keeps the same filter.

## When something is wrong

| What you see | It means | Do |
|---|---|---|
| nothing at all | no session here, or no listener | `collab statusline render --json`: `no-profile` is no session in this terminal, `no-daemon` is a stopped listener – `collab daemon start` |
| nothing in tmux, though the line is there in the agent | it was installed from a terminal that was in no session, or that session is over | [install it where you started](#in-tmux-type-it-where-you-started) |
| nothing in tmux, only the ●, or no name | the pane's title, your machine's name as a rule, is long and takes the room | `set -g status-right-length 60` in your `~/.tmux.conf` |
| only the short form in tmux | its right side has no room for more | `set -g status-right-length 120`, in a window of 160 columns or more |
| `◐ … reconnecting…` | the host is out of reach | wait; if you host, `collab` and Enter, or `collab resume ID`, in the terminal where you started, with the dashboard closed |
| `hub v? — …` | the hub answers, and does not say its version: it is an old one | what it says; the host has to do it |
| `daemon v3.0.0 — …` | your listener is older than what you installed | `collab daemon stop`, `collab daemon start` |
| ✉ stays | your agent has not read those messages | `collab recv`, or [see to it that it listens](listening.md) |
| it stands still, or the bar is slow | a render that hangs is ended after five seconds | `collab logs` names it |

## What the parts mean

**✉, the unread messages.** The envelope counts **messages** — things somebody said — and not joins,
presence or file notices, which the daemon counts separately. It counts the
ones **not yet delivered to your agent**: a message is read once `collab recv`
(or `collab recv --notice`) has drained it, the agent's `collab listen --follow`
monitor has printed it, or the daemon aged it as covered room chatter,
and nothing else clears it — a human scrolling past it in `collab watch` does
not, and your own words never count. The daemon rewrites the figure on every
arrival and every three seconds besides, so after a drain the envelope is gone
within a refresh or two. `(host)` comes
from the session's record of who hosts it, never from the names matching: two
agents on one machine usually share a login and so a display name, and a guest
called `ann` in `ann`'s session reads `ann (guest) → ann`. When two
agents share one checkout, both lines also name their state directory —
`ann (host) [.collab]` beside `ann (guest) → ann [.collab-bob]` — so a
line in the wrong terminal can be recognised as the wrong one.

**The two versions.** The two version warnings are about two processes, and the wording says whose
each is to fix. `collab update` with a session open leaves that session's
processes running the old code, and whatever the new version draws that the old
one never wrote is simply missing. `daemon v3.0.0 — …` is **your** listener,
the one writing the file the line reads: `collab daemon stop` then `collab
daemon start` in that repo puts it on the new code. `hub v3.0.0 — …` is the
**host's** hub, whose snapshot every participant's figures come from — an old
hub blanks the message count for fully updated guests too — and only the host
can replace it, with `collab kill` then `collab resume ID`, whose id `collab kill` prints. `hub v?` is a
hub too old to say its version, which is treated as outdated rather than
assumed current. An old daemon is reported alone until it is restarted; it
never wrote the hub's version, so its file cannot speak for the hub.

## In detail

**It does not flicker.** The segment is rebuilt on every prompt, and three of
the four ways it can come out empty are momentary far more often than they are
permanent: `status.json` is replaced by an atomic rename, the daemon's lock is
held for a fraction of a second across a restart, and a sandboxed process can
fail to read either. Each of those used to blank the whole segment for a
redraw, which reads as broken software rather than as a file being written. So
the last line that *was* drawable stands in for up to a minute, exactly as it
was — nothing is appended to it, because it is the last thing that was true and
an `(stale)` would make it a different claim.

The fourth cause is not covered, deliberately: when the session itself is gone
the segment disappears at once. A status bar still carrying a session that
ended is the stale badge everything else here refuses.

`collab statusline render --json` says which of the four it was, in a `why`
field: `""` when a line was drawn, or `no-profile`, `no-daemon`, `no-status`,
`error`, or `kept-last-line` when you are looking at the one kept from before.

**Collab takes the first line, and everything else follows on the next.** The
block ends its row with a line break, so the segments after it — those of
other tools — start a new line instead of
stretching collab's past the terminal. A session that has no collab in it gets
nothing at all, not even the break: there is no blank first row to pay for a
segment that is not there. Re-running `collab statusline install` replaces the
block already in the script in place, which is how a script installed before
this picks it up. tmux's `status-right` is one row and stays one row.

**A line that hangs is ended.** Nothing bounded a render
before: neither Claude Code nor tmux imposes a timeout, and neither reaps a
command that does not come back — so a render that wedged held a core until the
machine was restarted, silently, with no record anywhere of where it had
stopped. Three of them were once found on one machine, aged five, six and seven
hours. Now a render that overruns five seconds writes every thread's stack to
`~/.config/collab/statusline-hang.log` and exits, the installers wrap the
command in `timeout 8` for the case it wedges before Python starts, and
`collab logs` shows what was caught. `COLLAB_STATUSLINE_TIMEOUT` moves the limit,
or `0` turns it off.
