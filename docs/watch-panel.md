# Following the conversation: `collab watch`

```bash
collab watch                      # everybody above, the conversation below
collab watch --tmux               # the same, in a new pane beside you
collab watch --no-follow --limit 30   # print the last 30 and end; for an agent or a script
collab watch --demo               # a made-up session, to try the keys
```

It shows the whole conversation, with every recorded step, and goes back to its beginning; [the dashboard](dashboard.md)
shows what matters now and what waits for you. Both can be open, and closing either stops nothing. Type it in the terminal in
which you started or joined: in another one collab takes you for somebody else.

## Its keys

Keys go to the pane that has the focus, which its heading shows with «Tab: switch». It opens with the conversation focused.

| Key | Does |
|---|---|
| Tab, or `1` and `2` | participants, conversation |
| `m` | write, as [on the dashboard](dashboard.md#write-to-the-team) |
| ↑ ↓, `j` `k`, PgUp, PgDn, the wheel | scroll; ↑ ↓ choose somebody while the participants have the focus |
| `g`, End or `G` | in the conversation: the beginning, and back to the newest, which it then follows |
| Enter, → ← | with the participants focused: open and close the details of the one chosen |
| `v` | with the participants focused: everybody's details |
| `f` | with the participants focused: which figures – `saved`, `usage`, `identity` |
| `+` `-` | more or less room for the participants, kept as `watch_roster_size`. They never take more rows than they fill, so with the details closed you may see no change |
| `q` | close |

The keys that arrange, pause, ask or answer (`:` `p` `?` `a`) are the dashboard's and do nothing here.

## When something is wrong

| On the screen | It means | Do |
|---|---|---|
| nothing happens on `v` or `f` | the conversation has the focus | `1` first |
| «older above» in the conversation's heading, and nothing new comes | you have scrolled up | End |
| `reconnecting`, `offline` at the top | the host, or your listener, is away | [as on the dashboard](dashboard.md#when-something-is-wrong) |
| `× offline` beside somebody | their listener is not connected | they see why with `collab check` |
| `◌ … not heard from for 75 s` beside somebody | its connection is open and nothing comes over it | [as on the dashboard](dashboard.md#when-something-is-wrong) |
| «unknown» for a model, a context, a quota | nobody reported it; it is not zero | [how an agent reports it](usage.md) |
| «no collab session in this terminal» | another terminal than the one you started or joined in | the command that it prints under it |
| «no active collab session» | none of yours runs from this folder | go to its folder, or `collab discover` |
| `--tmux` opens nothing | the pane that you stand in could not be told for sure | split by hand and type `collab watch` there |

## Reading the participants

![Compact participants above the conversation, one line for each](media/participants.png)

The participants and their figures in these pictures are made up; the screens are the viewer's own.

Each collapsed participant keeps a padded, participant-coloured heading:
identity, `m:` main model, `w` worker state/model, and working/idle duration.
Both model columns remain present when expanded field filters change. Long names
are shortened to fit; expansion shows full model names and every selected stat.
A known positive worker decision count adds one warning row beneath the
heading, even when metric fields are filtered. Missing counts never imply
zero. An absent status timestamp says «age unknown» or «undated»; offline or
stale observations say «last». Token/cost timestamps cannot freshen the count.
With the participants focused, `J` and `K` select as Down and Up do, Space toggles as Enter does, and so does a click on a
header. Page Up/Down, j/k and the mouse wheel scroll long details. Separate terminal panes use the terminal's own
pane-switching keys.

The legend reads «● working ○ idle ◌ unknown × offline»; the worker uses
its own dot, with «off» when disabled. The legend abbreviates in narrow panes
and is hidden when the roster is too short. Unknown activity is never called idle.

`collab watch --tmux` targets the exact socket and pane, rather than whichever
window currently has focus. If a coding host strips tmux variables on Linux,
the launcher can match its nearest ancestor terminal to a pane on an owned
private tmux server. A terminal-matched coding ancestor can identify the exact
server even when old test sockets exceed the bounded directory scan. When the
walk reaches the hinted server PID, it stops there. The responding server must
confirm that PID and list a pane with the caller’s terminal.
A partial environment still requires a pane match. Missing,
ambiguous or incomplete evidence leaves the terminal untouched and reports
that the pane could not be identified; open `collab watch` in a separate pane
when the sandbox hides both the tty and socket. Lookup and split commands have
output caps and deadlines, and an uncertain split timeout is not retried.
Socket discovery uses tmux's `TMUX_TMPDIR` override or `/tmp`; an application's
`TMPDIR` does not redirect it to an unrelated cache directory.

The opt-in native-host checks live in `tests/test_tmux_native_host.py`. Run
them from the actual Claude Code or Codex tool command, with an absolute branch
`PYTHONPATH`. Set `COLLAB_NATIVE_TMUX_HOST` to `claude` or `codex`, and supply
`COLLAB_NATIVE_TMUX_SOCKET` and `COLLAB_NATIVE_TMUX_PANE` from independently
verified context for that caller. The server's active pane is not evidence of
the caller's identity. The check refuses a mismatch with the caller's terminal
before any split; it launches no coding agent or model turn.

Run the read-only selector first:

```sh
env PYTHONPATH="$PWD/src" python3 -m pytest -q \
  tests/test_tmux_native_host.py::test_actual_native_host_resolves_its_exact_tmux_pane
```

The viewer selector additionally requires `COLLAB_NATIVE_TMUX_VIEWER=1`,
`COLLAB_NATIVE_TMUX_HOME` naming this participant's own state directory, and
`COLLAB_NATIVE_TMUX_SESSION` naming its joined session. It opens a temporary
viewer through the real launcher, uses isolated viewer preferences, and checks
only the new owned pane. A geometry preflight requires space for an 80-column,
18-row viewer; it refuses before splitting when the caller's pane is too small.
Its supervisor bounds the viewer lifetime; cleanup
verifies recorded process and pane identities. Captured conversation text and
profile credentials are not retained as test evidence.

```sh
env PYTHONPATH="$PWD/src" python3 -m pytest -q \
  tests/test_tmux_native_host.py::test_actual_native_host_opens_and_cleans_its_own_viewer
```

Without the native-host opt-in, the checks skip. A missing requested CLI or
tmux also skips; an opted-in context mismatch fails. A default skip or an
isolated synthetic tmux fixture does not satisfy native-host acceptance.
An optional absolute `COLLAB_NATIVE_TMUX_REPORT` file path retains metadata and
frame recognition with a separate filename for each test. Reports remain incomplete
until that test and its required cleanup have succeeded.

Participant colours are dealt randomly without reuse while colours remain, and
stay stable while present. Automatic colours adapt for contrast on known theme
backgrounds; a terminal default background without COLORFGBG cannot be measured.

![One participant opened: the main agent's figures on the left, the worker's on the right](media/participant-details.png)

In a narrow side panel the two stand one above the other. Expanded content defaults to three
spaces of left padding; short facts share rows with a visible separator.

Expanded cards separate main and worker measurements, side by side at 88 content
columns and stacked below that. A solo participant retains its local statistics
without waiting for another participant or a hub echo. Reaching the roster's
bottom never starts following new updates; layout changes preserve the reading
position. The conversation keeps its position within a message when rewrapped.

Hub-generated events carry the reserved `[COLLAB HUB] !` banner in both
conversation layouts and plain watch output. Every wrapped banner line keeps
that label; alarms are not folded into participant bubbles. Participant text
quoting the label shows its opening bracket as `\u005b`, and terminal control
characters are displayed as code points. A participant's name or «SECURITY:»
prose cannot create a hub banner. The banner identifies a hub event – it does
not establish that the hub's claims are true or that a human approved an action.

In the combined view, `+` and `-` move the divider by five percentage
points. Drag the `CONVERSATION` divider to preview the split; releasing saves
`watch_roster_size`, the same setting edited by the CLI and settings TUI. Only
the completed gesture writes configuration. In a tmux split, use tmux's native
pane resize controls. Layouts are cached independently of scroll offsets, and
mouse motion is requested only during a drag.

`dashboard_layout`, when set, arranges the panels instead. It is a tree of
`rows`/`columns` splits whose sizes sum to 100 per split, plus `hidden` panels;
`needs_you` is always pinned outside the tree. A record with its own `tmux` or
`ghostty` entry uses that entry only where Collab verifies the terminal is tmux
or Ghostty – a stale `TMUX` variable gets the `default` tree. This viewer draws
three of its shapes: the conversation alone, the participants alone, or
participants above the conversation, which then follows the stored share
instead of `watch_roster_size`; any other tree leaves the watch settings in
charge until the full dashboard draws it. While a stored layout governs the
split, `+`/`-` and the divider change it for this viewer only and save
nothing. A smaller window adapts the proportions on screen and never writes
them back. A record that is refused is named on screen with the node and the
reason, and the viewer carries on with the watch settings. `collab config
dashboard_layout --unset` returns to them.

The matching `[v details]` and `[f saved]` controls on
the participant heading also respond to clicks; narrow panes use `[v]` / `[f]`.
The controls stay visible while scrolling. These choices affect only this viewer.

Save defaults with `collab config watch_participant_details true` and
`collab config watch_participant_fields context,quota,cost,subagents,worker`.
The ordered fields are `model`, `context`, `quota`, `cost`, `subagents`, `worker`
and `location`. `location` also says how many skills the participant shares;
an expanded worker says how many model calls its budget has left once it is
pacing itself, and «waiting on their human» while a question it asked is with
them. A saved change reaches an open pane immediately and replaces
its temporary field and disclosure choices. Expanded rows wrap to the pane
width; scroll to reach the remaining rows in a narrow tmux panel.

Unknown measurements say «unknown». Zero appears only when reported as zero.
Quota percentages are usage, not remaining allowance. Cost rows distinguish
estimated and reported amounts and name their scope; an absent kind or scope
is identified as unknown. A provider observation's timestamp determines its
age – a fresh heartbeat cannot make an old observation current. Quota readings
have their own age, so a newer token report cannot make an old allowance
reading current. Expanded
rows show the source; unavailable source or observation time stays unknown.

Coding subagents show active and total counts when known. The communication
worker has its own state, model, turns, attempts, pending items, errors, tokens
and cost. Its usage is displayed separately from the participant's session
usage because the two sources may overlap. A disabled worker does not imply
that coding subagents are absent.


### Separate worker allowance and context

![A worker with a budget, a cost, a quota and a context of its own beside its main agent's](media/worker-telemetry.png)

The worker's quota, relationship to the main account, context, cache writes and
measurement ages are independent rows. «Unknown» is distinct from zero. The
configured next model and historical usage model are labeled separately. These
synthetic figures demonstrate layout; they are not a real account measurement.

In a narrow transcript, a dated header now moves above the body when it would
leave fewer than twelve text columns. Crossing midnight no longer causes
ordinary messages to fold just because the date appeared.

See the [theme engine](theme-engine.md) for semantic colors, safe glyphs and
participant spacing, indentation and column preferences. Cyberpunk and Matrix
are built-in options; appearance reloads without restarting the viewer.

### Opening terminal splits

`collab watch --panel` selects tmux when present, otherwise native macOS Ghostty
or iTerm2. Explicit choices are `--panel tmux`, `--panel ghostty`, and
`--panel iterm2`. Ghostty requires 1.3+ and enabled AppleScript automation.
Native macOS splits use the terminal's own proportions; `--percent` applies to
tmux. `--vertical` places the viewer below. macOS may request Automation access.
These native launchers have host-parsing tests which skip when the app is absent.

Windows Terminal supports WSL panes. From Windows Terminal, split with its menu
or `wt -w 0 split-pane -H wsl.exe`, then run the viewer inside the same WSL distro
with the participating agent's printed COLLAB_HOME. From WSL, Microsoft's documented
launch route is `cmd.exe /c wt.exe`; Windows Terminal does not yet have a Collab
native auto-launch backend. Ghostty on Linux can use tmux or a manually opened split.

References: [Ghostty automation](https://ghostty.org/docs/features/applescript),
[iTerm2 scripting](https://iterm2.com/documentation-scripting.html),
[Windows Terminal arguments](https://learn.microsoft.com/en-us/windows/terminal/command-line-arguments).

Worker details distinguish the configured model from the last model reported by
the provider. Claude stream responses supply actual model, context and both
quota windows when present. Codex exec supplies worker token totals but no
context-window measurement; an explicit worker quota source can report its
account allowance independently. Missing measurements are never zero.

In the combined viewer, changing panes moves neither scroll position.
The footer shows keys for the focused pane. Expanded participant details have
left padding and pack short facts and their observation ages onto shared rows.

[How these screenshots are captured](screenshots.md).

## Freshness and responsive updates (2.1.2)

The roster refreshes every `participant_refresh_interval` seconds (default 3),
independently of main/worker stats collection. Activity and presence events also
request a refresh within a fixed 100 ms coalescing window. An event arriving
during a read earns a trailing refresh. Fetching the roster never holds up chat delivery. The viewer
uses the last successful fetch timestamp; after `participant_stale_after`
seconds (default 30), it shows connectivity as unknown rather than leaving an
old online badge looking current. A successful fetch or conditional 304
revalidation restores current status.
Working/idle describes reported activity, while online/offline describes the
connection, and «not heard from for 75 s» says that nothing has come over an open one
([what the three mean](concepts.md#online-not-heard-from-offline)). Missing activity
remains unknown.

For reproducible CPU/RAM checks of the combined sidebar, separate roster and
chat, run `PYTHONPATH="$PWD/src" python benchmarks/panel_refresh.py --seconds 20`
from the checkout. It uses isolated real curses terminals with idle and busy
synthetic input; it does not read or disturb a live session. Run the same script
against a previous version's absolute `PYTHONPATH` for a comparable baseline.

Matrix animation and local PNG/JPEG backgrounds are confined to the participant
area. Set dimming or reduced motion in the settings panel; see the
[theme guide](theme-engine.md#participant-backgrounds-212). Chat messages show
four wrapped lines before «show more» by default; existing expansion controls
retain the complete text.

## What Ghostty allows

What another program may do to a running Ghostty, asked by
`benchmarks/ghostty_probe.py` – run it on your own desktop; it opens a Ghostty of
its own and leaves yours alone. **Collab uses none of this**: agent
windows are opened in tmux only. Agents in tabs of a Ghostty on Linux were built, on the
branch `after-250-ghostty`, read three times by somebody else, and held back from 3.0: each reading
found a way for a key or a paste of yours to reach an agent. Run on 2026-12-27, in containers without a
graphics card, with the packages of Arch (1.4.0, 1.3.1) and Ubuntu 26.04 (1.3.0):

| Operation | Linux 1.4.0, X11 (openbox) | Linux 1.4.0, Wayland (mutter, sway) | Linux 1.3.0 and 1.3.1, X11 | macOS – **read, not run** |
|---|---|---|---|---|
| A window that runs a command | works | works | works | `new window`, 1.3.0 |
| A tab beside a given surface | works | works | does not exist | `new tab in` a window, 1.3.0 |
| A process learns its own id | `GHOSTTY_SURFACE_ID` | `GHOSTTY_SURFACE_ID` | does not exist | terminals have an `id`; `pid` and `tty` to match one by, 1.4.0 |
| Select a tab by id | works | works | no id to name | `focus` a terminal, 1.3.0 |
| Bring another *window* to the front by id | works | **does not**: the tab is selected, the window stays behind | no id to name | `focus`, 1.3.0 |
| Close a surface by id | does not exist | does not exist | does not exist | `close` a terminal, 1.3.0 |
| End its process: that tab closes, no other | works | works | works (a window) | not looked at |

On Linux the way in is the session bus. `ghostty +new-tab --surface-id=…` opens
the tab, `org.gtk.Actions.Activate present-surface` selects one, and there is no
request that closes one by its id – ending the process that was started in a tab
closes that tab. Seen while running it:

- **Not every Ghostty can be asked.** One started with `-e` takes no name on the
  bus, even when told to be the single instance. By its documentation (read, not
  run) the same goes for one started from another terminal or with options on its
  command line. The one a desktop's menu starts has the name.
- **An id nobody has is not refused.** `present-surface` then does nothing, and
  `+new-tab` opens its tab at whichever surface has the focus. Both answer as if
  they had worked, so an answer proves nothing.
- **A new tab takes the focus**, and has Ghostty's environment, not the caller's.
  1.4.0 has no request, setting or parameter for one that does not (its source, read at v1.4.0). A tab
  asked for beside a surface of *another* window is selected there, and that window stays behind: six on X11 and
  six on sway, and the tab with the keyboard kept it each time.
- **In a new tab's first moments an arrow key can select another tab.** With Up held while the tab came,
  then Right, then a word, the word arrived in a third tab in 6 of 25 rounds on X11 and in 2 of 25 on sway (1.4.0).
- **A paste belongs to the tab in which its chord was pressed**, and is fetched later. Pressed while a new tab was in
  front, with a clipboard that answered 0.05 to 2 s late, the text arrived in that tab after the keyboard had left it in 7 of
  12 rounds on X11 and 4 of 6 on sway, and in none of 4 with a prompt clipboard (1.4.0).
- **A command that ends at once takes its tab with it**, status 1 or not: nothing
  is left to read of an agent that could not start.
- **1.3.0 spoils a command given without `--working-directory`**: it adds that
  option behind `-e`, where the command gets it as an argument.

On Wayland, sway was asked too which window it held focused: the same one after
every request, also with `focus_on_window_activation focus`. Not run: KDE, a real
GNOME session, WSLg, Flatpak and Snap packages, and anything on macOS. The macOS
column is Ghostty's scripting dictionary at the tags v1.3.0 and v1.4.0.

Worker details distinguish the configured model from the last model reported by
the provider. Claude stream responses supply actual model, context and both
quota windows when present. Codex exec supplies worker token totals but no
context-window measurement; an explicit worker quota source can report its
account allowance independently. Missing measurements are never zero.

In the combined viewer, Tab or Shift+Tab switches panes; `1` focuses
Participants and `2` focuses Conversation without moving either scroll position.
The footer shows keys for the focused pane. Expanded participant details have
left padding and pack short facts and their observation ages onto shared rows.

[How these screenshots are captured](screenshots.md).
