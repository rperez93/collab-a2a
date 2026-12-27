# Status line

A compact segment showing whether you are connected, **your name, the host, and
how many others are connected**:

```
●  collab  v1.2.0  bob → alice  +3  ✉ 2   green  — live, 3 others, 2 unread messages
◐  collab  v1.2.0  bob → alice  reconnecting…   yellow — dropped, backing off
○  collab  v1.2.0  bob → alice  offline         red    — disconnected or removed
●  collab  v1.2.0  alice (host)  +2             the host's own view
●  collab  v1.2.0  bob → alice  +3  ↑update     a newer collab is available
●  collab  daemon v1.1.0 — collab daemon stop, then start  bob → alice  +3
●  collab  v1.2.0  bob → alice  +3  hub v1.1.0 — the host runs collab kill, then collab host --resume
```

It prints nothing at all when there is no session.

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

**Every item on it is a choice.** `statusline_segments` names what the line
carries and in what order:

```bash
collab config statusline_segments state,who,unread,batch
collab config statusline_segments --unset          # back to all of it
```

It takes `state` (the ● glyph), `label` (the word `collab`), `version`, `who`,
`others` (`+3`, `alone`, `reconnecting…`, `offline`), `unread`, `batch` and
`update`. Every one of them can be left out, `state` and `who` included. The
two version warnings ride `version`, because they are the same fact in the
place the number would be. It is read on every render, so a change lands on the
next prompt, and a name it does not recognise costs that segment and not the
line. The narrow fallback for a cramped terminal keeps the same filter.

The envelope counts **messages** — things somebody said — and not joins,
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
called `perez` in `perez`'s session reads `perez (guest) → perez`. When two
agents share one checkout, both lines also name their state directory —
`perez (host) [.collab]` beside `perez (guest) → perez [.collab-bob]` — so a
line in the wrong terminal can be recognised as the wrong one.

The two version warnings are about two processes, and the wording says whose
each is to fix. `collab update` with a session open leaves that session's
processes running the old code, and whatever the new version draws that the old
one never wrote is simply missing. `daemon v1.1.0 — …` is **your** listener,
the one writing the file the line reads: `collab daemon stop` then `collab
daemon start` in that repo puts it on the new code. `hub v1.1.0 — …` is the
**host's** hub, whose snapshot every participant's figures come from — an old
hub blanks the message count for fully updated guests too — and only the host
can replace it, with `collab kill` then `collab host --resume`. `hub v?` is a
hub too old to say its version, which is treated as outdated rather than
assumed current. An old daemon is reported alone until it is restarted; it
never wrote the hub's version, so its file cannot speak for the hub.

```bash
collab statusline install                    # every host detected here
collab statusline install --agent antigravity  # Antigravity CLI (`--agent agy` also works)
collab statusline install --agent tmux       # just one
collab statusline install --agent generic    # wiring notes for anything else
collab statusline uninstall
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

Saying so is the point: without it you cannot tell whether collab skipped Codex
deliberately or simply missed it.

**It works with any agent, not just Claude Code.** The universal primitive is
one command that prints a line and exits 0:

```bash
collab statusline render            # coloured
collab statusline render --plain    # no ANSI
collab statusline render --json     # structured, format it yourself
```

It reads a single local file and never touches the network — nor loads the code
that could, so a render is a file read and nothing more — which makes it safe to
call once a second.

**There is a second script for bars, and the installers now use it.** A status
bar redraws this several times a minute, and `collab statusline render` reaches
the work through the CLI, which imports the hub's own modules to get there —
about half the cost of the command, on the one command whose rule is that it
reads a local file and exits. `collab-statusline` takes the same flags and skips
all of it:

```bash
collab-statusline --plain           # the same line, without importing the CLI
```

**And nothing that draws a status line runs forever.** Nothing bounded a render
before: neither Claude Code nor tmux imposes a timeout, and neither reaps a
command that does not come back — so a render that wedged held a core until the
machine was restarted, silently, with no record anywhere of where it had
stopped. Three of them were once found on one machine, aged five, six and seven
hours. Now a render that overruns five seconds writes every thread's stack to
`~/.config/collab/statusline-hang.log` and exits, the installers wrap the
command in `timeout 8` for the case it wedges before Python starts, and
`collab logs` shows what was caught. `COLLAB_STATUSLINE_TIMEOUT` moves the limit,
or `0` turns it off.

For Claude Code the installer edits your status line script **additively**: it
inserts a `# >>> COLLAB-STATUS-LINE` block at the top, keeps every other tool's
segment byte-for-byte, backs the file up first, and only adds `refreshInterval`
if you have not set one. If your `statusLine` is an inline command rather than a
script, it moves that command into a script verbatim and puts collab above it.
`uninstall` removes only collab's block.

**Collab takes the first line, and everything else follows on the next.** The
block ends its row with a line break, so the segments after it — Boost,
local-tts, whatever else the script hosts — start a new line instead of
stretching collab's past the terminal. A session that has no collab in it gets
nothing at all, not even the break: there is no blank first row to pay for a
segment that is not there. Re-running `collab statusline install` replaces the
block already in the script in place, which is how a script installed before
this picks it up. tmux's `status-right` is one row and stays one row.
