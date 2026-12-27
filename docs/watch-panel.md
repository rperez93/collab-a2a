# Reading the live participant panel

![Compact participants above the conversation in the current viewer](../assets/participant-panel.png)

The screenshots use the released terminal renderer with synthetic participants
and usage figures. The combined view above is 90 columns wide; the full
[coding-agent and viewer window](../assets/demo.png) is 168×38.

Each collapsed participant keeps a padded, participant-coloured heading:
identity, `m:` main model, `w` worker state/model, and working/idle duration.
Both model columns remain present when expanded field filters change. Long names
are shortened to fit; expansion shows full model names and every selected stat.
A known positive worker decision count adds one warning row beneath the
heading, even when metric fields are filtered. Missing counts never imply
zero. An absent status timestamp says «age unknown» or «undated»; offline or
stale observations say «last». Token/cost timestamps cannot freshen the count.
Up/Down (or J/K) selects participants. Right opens, Left closes, and Enter/Space
or clicking a header toggles details. Page Up/Down, j/k and the mouse wheel scroll
long details. In the combined view, Tab or Shift+Tab changes panes; `1` focuses Participants
and `2` focuses Conversation. Separate terminal panes use the terminal's own
pane-switching keys. End/G in the conversation resumes live following.

## The dashboard

**The dashboard** is a third view of the same viewer, the one a bare `collab`
opens (`collab watch` keeps its two-pane view). Top to bottom it draws:

- **the title bar** – the session's title, who you are, the daemon's state
  (`live`, `reconnecting`, `offline`) and the time;
- **the goal line** – the session's goal, its id and revision and how it stands
  (`GOAL g_… r3 · working  “ship the parser”`; «not begun», «BLOCKED», «reported,
  waits for verification», «VERIFIED») when one is set; until then the open batch and how much of
  it is done (`BATCH parser · 2 of 5 done`); else «no goal yet»;
- **the NEEDS YOU strip** – pinned under the goal at every size; no layout and
  no screen size can hide it (see below). It is one row while nothing waits and up
  to three of a 24-row screen, five of a 40-row one, while something does;
- **the panels**, laid out from `dashboard_layout`, or, when that is unset, team
  over a recap and health on the left and tasks over the conversation on the
  right;
- **the key line** at the foot, which a notice replaces while it is current.

A direct message between two other participants appears nowhere on the
dashboard – not its text, its time, its endpoints or its count. Everything a
peer wrote is drawn as text: a control or escape sequence in a name, a title or
a message is shown, never obeyed.

**The panels.**

| panel | what it shows |
|---|---|
| TEAM | who is expected from another machine (`team_remote`) and not here yet, last; and each participant, local or REMOTE by machine; what they are doing; and their context and quota – «?» where nothing was reported, never 0. What they are doing is what they say themselves; where they say nothing newer, the last word there is of the goal they hold and when it was said («goal: “…” · working, said 06:16», «BLOCKED», «given, not begun»), from the events you received and no others; else «has not said what it is doing». Who settles a request is seen to, by the two it is between and nobody else: «settling a request of yours», «asked about a request of yours, waits for the answer». The goal line, TASKS and TEAM say how a goal stands from one source, the later of the hub's list and the events you received. A long line goes on in the next row while the panel has rows to spare; and who reviews each one, once a review has been assigned (below) |
| TASKS | owner, state and the last evidence; while there are no tasks and there is a goal, who holds it, how it stands and its checks; a task whose dependencies are not verified yet says «waits for T_a, T_b» |
| CONVERSATION | the newest that fit of what was said and, in words, of what was done: «asked claude-1 for something», «set a goal for codex-1: “…”», «is working on the goal: “…”», «verified the goal». What somebody wrote stands in “…”. What needs somebody always has a row, in the colour of a warning: blocked, stopped, rejected, cancelled, paused, a launch that did not happen. Steps that only carry another along – a launch on its way, a request taken up or settled, a goal's delivery, who reviews whom – have none: key `4` has each of them, with its id |
| SINCE YOU LEFT | what arrived after the dashboard last closed, from a cursor of its own – reading it marks nothing read; and, «on the session's record», what happened to the work since your last visit (goals reported, verified, cancelled; tasks handed off; pauses; failed launches), counted by the hub over what you may read. The visit mark moves, when the dashboard closes, to what it showed. A first visit shows no record lines; a hub that did not answer is «not read (hub did not answer)», and a record read and empty is «nothing new» |
| HEALTH | the session's machinery – see below |
| TIMELINE | what happened to the work, newest last: task moves, joins, files (hidden by default) |
| GOAL | the goal and its acceptance checks (hidden by default; its line is always pinned) |
| SCENE | the team map, drawn from the events you may see (hidden by default) |

**What a large session costs.** Nothing is laid out again until something changed: a
frame like the last takes 0.054 ms of processor, whatever the session. One that changed
takes 1.75 ms with four participants and 200 events of goals (at rest, 2026-12-27; 0.94
in 2.5.0). On a machine at work it was some 6 ms with 2,000 events and 18 with 200
participants as well, against 3 and 4 in 2.5.0, and a new event there took about 80 ms
where it took 470. All of it is per change, and never per second.

**Keys** (outside a text line):

| key | does |
|---|---|
| Tab, Shift+Tab | move between the panels on screen |
| `1`, `2`, `3`, `5` | go to TEAM, CONVERSATION, TASKS, HEALTH; one that is not on the screen opens over the others, and Esc goes back |
| `a` | answer the question that NEEDS YOU shows first about a request of yours. It opens a line there, under the whole question and the name of whoever the answer goes to; Enter sends it, as `collab intake answer` does, the foot then says what was answered and to whom, and Esc sends nothing. Refused, your words are still in the line, with the reason. Where the hub does not take it yet, it is queued and goes out by itself, and NEEDS YOU says so until it has; where the question had an answer already, that one stands and you are told. It approves nothing. A line that arrives all at once, a paste or one typed by a program, closes the form that its first letter opened, and text that came so while the form was open is sent only by a second Enter; a program of yours that types one key at a time, as a hand does, cannot be told from you, and could as well run the command |
| `4` | every step, each with its id: TIMELINE over the panels, whatever the layout. ↑/↓ scroll, Esc or `4` goes back. It has the last 200 events and what came since; `collab watch` has the older ones |
| `z` | zoom the focused panel, and back |
| `b` | TASKS shows only what is blocked – failed, rejected, waiting on input, or waiting for a dependency – and counts it in the heading |
| ↑/↓ or `j`/`k` | in TEAM, pick a participant |
| `s` | give one goal that waits for you to its agent, or start the agent for it, where NEEDS YOU names one: only where this machine [starts agents by itself](settings.md#an-agent-started-by-itself), which it does in a session of your own participants alone; in any other the key is not offered. That goal and no other; if it is changed before the request arrives, in its newer words |
| `c` | go to the picked local agent's window, when the launcher service recorded one; otherwise it says why. The lookup runs in the background and never freezes the view |
| `m` | write a message (the composer, below) |
| `!` | feedback on the newest event shown: of those in CONVERSATION, or of every step while `4` is open (below) |
| `?` | ask the session's record: type a question, Enter. It reads at most the first 5,000 rows, and says so when there are more. The rows that answer it take the whole view, under your question and how it was read – the same rows `collab ask` prints, and no model. ↑/↓ scroll, Esc brings the panels back. Nothing you have not read is marked, nothing is written down, and the question is gone when you close it. Memory: some 6 MiB for the longest read of an ordinary record, about 20 for one made only of disputes; a hub that answers with pages made to fill memory is refused, at the cost of a short peak of up to about 29 MiB |
| `:` | a layout command (below) |
| `r` | run the focused panel again, if it is [a script of your own](panels.md) |
| `p` | pause new goals, launches and wakes for everybody: it asks why, in the foot; Enter shows the reason back in quotes, and Ctrl-X pauses, as `collab pause` does and with its refusals. Everybody's dashboard shows the reason beside your name. While the session is paused the foot says `p resume`, and the key asks whether to lift that pause, with whose it is, since when and why; Ctrl-X lifts that one and no other: one made meanwhile is asked about anew. No letter and no Enter is ever a yes, so a message typed or pasted into the dashboard by mistake pauses nothing and lifts nothing. While the hub is away a pause is queued, and takes effect when the hub is back within five minutes; until then `p` asks whether to take it back, which `collab unpause` does too. Esc changes nothing |
| `u` | take back the last layout change, as `:undo` does: one step for each press, however long you hold it. A change made «for this session» goes first |
| `q` | quit |

**A line that arrives all at once is a key for nothing.** Typed by a program, or pasted
into the wrong window, it opens no composer, no line and no answer, starts and pauses
nothing and does not end the viewer by a letter it happens to have; you are told once at
the foot, and an Enter behind it leaves that standing. To know such a line by its first letter, the keys that open something or
act – `m a : ! ? s c r p u q` – wait 20 ms for another behind them, so each of them answers that much later. What you
paste into a composer or a line that you opened yourself is taken as text, from 0.2 s after the key that opened it. Keys that
only show or move something – the arrows, a held one too – are never asked. What it cannot know: a program that types as
slowly as a hand, a line that is held up for longer than 0.2 s after its first letter, which reads as a paste of yours; and two keys of your own that wait together
behind a slow screen, or a paste made while it stands still, which are dropped, and you are told.

**NEEDS YOU** lists what is waiting for you, and nothing else. Each line is drawn
only when the daemon reports its figure, so an older daemon draws nothing
rather than a reassurance it never gave. With nothing there it says «NEEDS YOU:
nothing waiting». Not shown here is a peer asking your agent to run a skill: that
is listed by `collab skills requests`. It can show:

- «paused by lead: “release freeze” · since 10:34 · no new goal, launch or wake starts until it is lifted; the
  task board stays open» – shown
  to everybody while the session is paused: reports, cancellations and verification go on too.
  A pause that came from an approved policy change has no reason and says
  only who;
- «goal g_… is reported done, and nobody else is here to verify it: collab goal show
  g_… · collab goal verify g_… --result verified» – a goal given on your behalf, from
  your request or by you, that no other member is there to look at, or that none has
  verified for the 15 minutes after which a review asks. Look first; `--result
  rejected` sends it back;
- «N worker decisions pending · collab worker pending» – your conversation
  worker has questions only you or your agent can answer;
- «hal asks: “which repository?” · collab intake answer "…"» –
  somebody who took up a request YOU made is asking about it, and only you can
  answer, with the command the line ends with. Where several questions wait, the
  command names this one. The question is shown to you and
  to nobody else, cut at 160 characters, or shorter where the command would not fit
  after it; `collab intake show` has all of it;
- «team request in_… from ann · unclaimed» – somebody asked the team for
  something and nobody has taken it up. Only its id and who asked are shown,
  never what they asked: that stays between them and whoever claims it. Your
  own request is not listed here;
- «g_… needs a person · collab goal show g_… · goal unheld. …» – this
  machine's daemon has done what it could about a goal and leaves it to you.
  Where the reason does not fit, the command, typed on this
  machine, prints the whole of it after «put to you here»;
- «2 sub-agents of this agent were still running when it ended, and may be yet» –
  for a Claude Code agent that collab started. Collab ends none. It goes when the
  agent is started again, or a day after you were first shown it;
- «outbox full: N requests waiting for the hub, nothing more can be queued ·
  collab status» – requests you made (a `collab bring`, a task move) have not
  reached the hub, and no more can be held; the hub is down or unreachable;
- «the hub asked to wait: N requests queued, next try in Ns · collab status» –
  the hub answered «not now»; they are sent again, with the same ids, when the
  wait is over;
- «goal g_… r1: did it reach you? collab goal received g_… · collab goal retype
  g_…» – a goal this machine may have typed into your agent's window but cannot
  be sure of; it is never typed again on a guess, so you say which. «goal g_… r1
  cannot be typed here: no thread bound» – a goal addressed to you whose
  agent has no window to type it into, or bound none within five minutes (30
  seconds for an agent that only listens); «goal g_… r1: no agent in the pane ·
  collab goal retype g_… once it is back» – a goal offered to a window whose
  agent had gone back to its shell, never typed. Four of each kind are shown,
  and the read slows down by itself if the store behind it has grown large;
- «remote prompt … from p_… waits for your approval · collab remote show …» – a
  participant on another machine offers your agent a prompt or a goal, and it
  runs only if you accept it. The line gives the offer's id and kind and the
  sender's id, never the sender's words: those are in `collab remote show`,
  beside what you would be approving. Four are listed, the soonest to expire
  first, then how many more. While the dashboard is open an offer that is
  overdue expires, as it does when you run `collab remote pending`;
- «yours to decide · collab decide d_… · collab dispute list · about goal g_…,
  between A and B» – participants disagree and the session's rule picked you to
  settle it: the second command shows what each side wants, the first takes your
  choice and your reason;
- «worker failing; messages delivered directly (class · N failed turns) ·
  collab worker status» – your worker has failed enough turns in a row to let
  go of the inbox, so peer messages now come to your agent directly;
  «worker failing; messages wait for it» while it is still failing but holds
  them.

**HEALTH** says where each figure came from, and «not reported» for what
nobody reports. In the layout you never changed, a screen under 100 columns or 30 rows
leaves it out while nothing in it is a warning; key `5` opens it. What is wrong is hidden by
no size: the panel comes back, with that first and a count of the warnings that do not
fit, and where even that has no room the foot of the screen says it. A notice at the
foot goes by itself after ten seconds.

- the host, and the daemon's state; how many members are online, you among them, and how many were not heard from; the tunnel of this
  machine, as «none», «up», «no address yet» or «failed» with the class of the error;
- for the HOST only, the hub's own check of the public route: «public route:
  verified 2 min ago», «last checked 1 h ago (verified then)» once a verdict is
  over five minutes old, «UNREACHABLE (3 tries, next in 40 s)», «answers for
  ANOTHER SESSION», «rate-limited by other callers», or «not checked yet». The
  age is always shown, and a verdict whose age the hub does not send is never
  called verified without «age not reported». It is the hub asking its own
  address, not proof that a guest elsewhere can reach it;
- who keeps a copy of the session and how old it is: «standby: friday · its copy is 3 min old, 12 events since», from the
  hub's answer to every member, asked once a minute (`collab standby status`). A warning where that machine cannot take over because its collab is of another version, where the hub calls it something this version does not know, where the copy lacks shared files, none
  has arrived, nobody may be sent one, or it is over ten minutes old and lacks events. «standby: none · only the host
  holds this session» is said only where somebody is here from another machine. An answer older than three minutes says
  its age. Beside the host stands its term once the session has moved to another host: the highest that was proved to this machine;
- «assignments: running», or «goals, launches and wakes: PAUSED – see NEEDS YOU», or «not reported by
  this hub» for a hub from before the pause existed;
- «reviews: none yet, the first look within 60 s» – in a session's first minute;
- «reviews: nobody is assigned any» – nobody is looking at anybody's work, so an
  empty list of issues says nothing about how it is going. Not shown for a hub
  too old to take reviews;
- «open issues: N», with the newest two by participant or goal and condition:
  «asked», «not asked», or «unreachable» for a holder nobody could reach;
- «disputes: N you may see», or «N yours to decide» – only those you are a party
  to, opened, or are the one to decide; the hub does not list the others to you;
- «reviews: looked 10:48:40, every 60 s» – when this machine's daemon last looked
  at those it reviews, and how often it does; «LATE» once two looks in a row have
  not come, «did not see everything» when the last one was cut short, «off on this
  machine» with the interval at 0. Nothing while the daemon is not running;
- «station journal unreadable (class): launches cannot be checked · collab
  check» – the launcher service cannot read its own record of what it started;
- «listener left running for <slots>: whether its agent is there could not be
  told» – after a restart the launcher service could not see whether those
  agents are still at work, so their listeners were left rather than stopped;
- «outbox: N waiting for the hub · oldest Ns · K KiB» – requests on their way,
  not yet a problem;
- «worker: <state> · messages read by the worker | direct to you»;
- «diagnostics (daemon): recording · N records lost · last error class» – what
  the daemon's diagnostic record failed to keep, while it is happening.

The launcher service's two lines, and the requests above, are asked for in the
background every ten seconds; a hub too old to hold private requests is asked
once and then left alone.

**Who reviews whom** is on each participant's row under TEAM: «reviewed by hal»,
«(from another machine)» when nobody nearer could, «(OFFLINE)» or «(not reviewing
now)» when the reviewer is away or has its reviews off – until the hub confirms
another, nobody is looking – and «watches itself, nobody else does» for a
participant that is its machine's only reviewer. A first line, «nobody reviews:
ann, bob», names those who are here with nobody looking. It is the hub's own
list, read every ten seconds; while the hub does not answer, the last one stays.

**When the agent follows with `collab listen`** (how a Claude Code agent
hears the session), it is told of waiting messages by a notice – «Collab: N new
event(s) … run `collab recv --notice`» – rather than woken. While a failing
conversation worker has let go of the inbox those notices carry the peer
messages too, and what the agent reads that way is the agent's: when the worker
recovers it does not answer them a second time. A message whose wake could not
reach the agent's window stays the worker's to answer, so nothing is dropped
between the two.

**Feedback where it happens.** `!` opens a feedback line on the newest event
the dashboard shows you, fixed at that moment: type `helpful`, `slow`,
`incorrect`, `redundant` or `missed`, optionally followed by your own words,
and Enter. The mark itself holds only its kind and the event's number – and,
when the event recorded an operation, that operation, so an issue draft can
carry the operation's whole linked trace from every machine whose records it
has. Your words are kept in a private file of their own and never in the
diagnostic records. The issue draft says «NOT SENT» at the top, shows your
words as yours, passes the trace records through the same closed
vocabularies as `collab logs export`, and points out anything in your own
text that looks like an address, a path or a secret before you share it.
Nothing is posted.

**Changing the dashboard's layout.** `:` opens a command line at its foot:
`place <panel> left|right|above|below <target> [n%]`, `move …` with the same
words, `resize <panel> n%`, `stack <panel> under <target>`, `hide <panel>`,
`restore <panel>`, `panel add <name>` and `panel remove <name>` for
[panels of your own](panels.md), and `undo` (the last ten layouts saved by such
commands on this machine). A target may be `all`: beside or under everything. Several
changes separated by `;` are made together or not at all. `collab layout "…"` takes the
same words from outside the dashboard, so your agent can do it for you. End
a command with `for tmux only` or `for ghostty only` to change that terminal's
layout alone, or `for this session` to change only what this viewer shows until
it closes. The saved layout is the person's, not an agent's: every agent of
one person on one machine shares it, and other people and machines keep their
own. A change is checked first – an impossible one is refused with the
panel and the reason – then drawn, then written to `dashboard_layout`, and only
then does the line say «layout saved for …». If the write fails it says
«layout applied, NOT saved» with the reason, and the settings file is left as
it was. If another terminal saved a layout since this one read it, nothing is
overwritten: `:reload` takes theirs, `:merge` applies yours on top of it.

**The dashboard's own window** in tmux is called `collab` while the dashboard is
open, unless you gave that window a name or a naming format of your own.

**Agent windows in tmux** (`terminal_layout`; the launcher service arranges
them): `windows` gives each
agent a tmux window of its own, named after its slot; `tiled` puts every agent
in one window, `collab-agents`, beside the dashboard's; `focus` puts the chosen
agent beside a compact dashboard about 40 columns wide and leaves the others in
their own windows. Switching layouts moves the agents' panes and never restarts
an agent – each process, and its conversation, carries on. On a window too
narrow for both (under about 100 columns) `focus` zooms the agent to the whole
window instead; the tmux prefix and `z` return. Windows you opened and panes you
split beside an agent are left where they are, the pane you were in is active
again afterwards, and asking for the layout you already have changes nothing.

On the dashboard the composer also offers each of your agents that has a tmux pane on this
machine as `to: codex-1 · TYPED INTO ITS PANE on this machine, whatever it shows`. That is no
message: your words are typed there and entered, at once
([what that means](security.md#typing-into-your-agents-panes)). Afterwards the line says into which pane and when, which program was in
front, and that nothing is known of its being read. Your words can stand there unsent: an agent that is slow to read
may take them and their Enter for one paste. If something other than that agent would get them, nothing is typed, the
line says what is there, and your draft stays. Where the agent is there and only another program seems to have its keys, or
the agent's own seems to read none, Ctrl-G types that draft all the same, once.

With the host out of reach your message is refused, nothing is sent and the draft comes
back. Ctrl-K then keeps that one message on this machine until the host is back, an hour
at the most – what `collab send --when-back` does. While it waits, the HEALTH panel
and `collab status` show it with the command that takes it back.

`m` opens the composer at the foot of the viewer. Its first line always names
who you speak as and where the message goes – `to: room general`,
`to: codex-1 (local) · direct`, `to: friday (REMOTE machine-3f2a91) · direct` –
before anything can be sent. The destination is chosen in its own field (Up/Down,
or the first letter of a name); Tab moves between it and the text, so a literal
`@` in a message is just text. A direct message is addressed by participant id:
if that participant is renamed the draft still goes to them, and if they have
left the send is refused and the draft kept. Enter sends in the background; a
pasted line break stays in the message rather than sending half of it. The line
beneath shows only what was confirmed – «sending», «queued for your worker»,
«stored by hub #seq» and, for a direct message, «recipient status unknown» –
never «delivered» or «read». A refusal or an unreachable hub is «not sent»; a
connection lost after the message left is «outcome unknown», because the hub
may have stored it – check the conversation before resending. Either way the
draft comes back (Ctrl-R restores it if you have started another), and the
result stays on screen after the composer is closed. Esc closes the composer
and keeps the draft; while it is open, every key, `q` included, is text. In a
repository where two agents hold state and nothing says which one the viewer
is, the composer refuses to send, as `collab send` does.

Above it, the last four **protected requests** you sent with `collab remote offer`:
`to: friday (REMOTE machine-3f2a91) · protected request → awaiting their approval ·
expires 10:49 · arrival not reported · rq_…`, then «approved by them», «submitted to
their agent · read or begun: not reported», «answered · collab remote result rq_…», or how
else it ended ([the states](remote-requests.md)). In the dashboard only, read every ten
seconds. They are shown here and sent by that command: it needs the id of the receiver's
coding session, which the roster does not carry.

The last destinations are not a room or a person but a **work request**:
`to: team · private request`, and, in a session with one orchestrator,
`to: orchestrator codex-1 · private request`. A request is not a message: it is
what `collab intake new` makes, refined in private with whoever takes it up,
and its words never reach the room. The line beneath names it at once –
«request in_… recorded (revision 1) · unclaimed» – and when the hub does not
answer it still names the id and gives the draft back. While that request has
not reached the hub, sending the same text again resends that same request; and
while it is still open there, the same text is still that request and not a
second one. A request refused before it left
– over 4,000 characters, say – is «not sent», with the reason. Questions about
it come back to you under NEEDS YOU.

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

![Expanded main and worker details in a 120-column pane](../assets/participant-details.png)

The [52-column capture](../assets/participant-panel-narrow.png) shows details
stacked and wrapped in a narrow side panel. Expanded content defaults to three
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

In the combined view, `+` grows the roster and `-` shrinks it by five percentage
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

`v` toggles all participant details; `f` cycles the saved fields, usage fields,
and identity fields. The matching `[v details]` and `[f saved]` controls on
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
worker has its own state, model, model calls, inbox steps, pending items, errors, tokens
and cost. Its usage is displayed separately from the participant's session
usage because the two sources may overlap. A disabled worker does not imply
that coding subagents are absent.


### Separate worker allowance and context

![Main and worker usage in the actual terminal](../assets/worker-telemetry.png)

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

### What Ghostty allows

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
