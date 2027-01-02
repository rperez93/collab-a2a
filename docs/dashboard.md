# The dashboard

One screen from which you see your team, answer what it asks, write to it and arrange
what you look at. A bare `collab` opens it, and starts your team first if it is not
running ([get started](getting-started.md#start-your-team-with-one-command)). Closing it
stops nothing: the agents and the session go on, and `collab` brings you back.

![The dashboard: team, since you left and health on the left, tasks and the conversation on the right](media/dashboard.png)

From the top:

- **The title**: the project and the session, who you are, whether you are connected (`live`,
  `reconnecting`, `offline`: [what to do then](#when-something-is-wrong)), the time.
- **The goal**, once there is one: its id, its revision, how it stands («not begun», «working»,
  «BLOCKED», «reported, waits for verification», «VERIFIED») and what it says. Until then the
  open batch and how much of it is done.
- **NEEDS YOU**: what waits for you and for nobody else. It is always there, whatever
  you hide and however small the window is.
- **The panels.** You choose which, and where.
- **The keys**, and for a moment what the last one did.

## What needs you

![NEEDS YOU says that claude-1 asks whether to round each line or the sum once](media/needs-you.png)

Each line says what it is and ends with the command that answers it. Here an agent
that took up your request has a question. **Press `a`**: a line opens under the whole
question and the name of whoever the answer goes to. Enter does not send it yet: the foot shows once more what goes and to whom,
«to claude-1: “The sum once.”? Ctrl-X: yes · Esc: no». Only **Ctrl-X** sends it, and no Enter does, however often you press it. In a narrow window the foot has the two keys alone. The name and the last three rows of your answer stand above it then, as far as the window has room, so the beginning of a longer answer is not on the screen, before the Enter or after it: make the window wider to read it, or send it with `collab intake answer "…"`. Write on
instead, and the next Enter asks again. Esc sends nothing. Once it is sent the foot says
«answered claude-1: “The sum once.”». `collab intake answer "The sum once."` does the same from the shell. If several questions
wait, each command names the one it answers, and `a` takes the first.

`a` answers a question about your own request. It approves nothing, and no answer is sent by an Enter, typed or pasted.
**If the question still stands, the key was not taken: press Ctrl-X again.** The foot says so, «not taken, it came with the key before it», where a slow
connection handed the two over together. If you look away you may believe that it went. In a window too small for the dashboard Ctrl-X
sends nothing either, since the question was not to be seen: make the window larger, and press it again. A pause is different in a window that is narrow and not too small: [there it goes, though its keys are not all on the screen](#pause-and-lift-it). Where
Ctrl-X is taken before it reaches the dashboard, in a terminal inside emacs for example, answer with `collab intake answer "…"`. If the hub does not take the answer yet, it is queued and goes out by itself, and NEEDS YOU says so
until it has. [All the lines there can be](#every-line-of-needs-you) are listed below.

**If `a` says «this screen is too small …», type nothing, not even «yes»: no field has opened.** What you type then is not an answer, and its letters [act as keys](#keys). An `s` gives the go-ahead for a goal that waits, where you have [switched that on](settings.md#an-agent-started-by-itself). A `p` opens the line for a pause, and the Enter and Ctrl-X
of an answer then **pause everybody,** with the rest of the word as the reason; where work is paused already, an answer that ends with a `p` lifts that pause. The line «this screen is too small …» goes at the first letter you type, and at 24 columns it is cut, «this screen is too sm…».
Make the window larger and press `a` again, or answer with `collab intake answer "…"`. How large goes by the question. A short one needs 13 rows at 24 columns and 9 at 80; by reckoning one of 400 letters needs 25 at 40 columns, which a pane of 40 by 24 has not.
If the last line begins with «pause» or «lift», press Esc and not Ctrl-X, and wait a second before the next key. If everybody was paused by it, `collab unpause` lifts the pause, or `p` and Ctrl-X. 3.0 waits for the cure.

Whether the last line shows the keys or not, Ctrl-X sends the answer and Esc sends nothing. If you make the window very low after you have typed, your words may stand on no line, and Ctrl-X sends them all the same.

![The answer being typed under NEEDS YOU, with the question and what the agent would do](media/answer.png)

**Type the commands it names in the terminal of the dashboard, after `q`.** Closing it stops nothing, and `collab` brings it
back. A terminal is a member of its own to collab: in another window the same command does nothing, says who you are in the first one, and
prints the command as you can type it there, with `COLLAB_HOME=…` before it. An agent's session it names to join, and not as yours.

«nothing waiting» means nothing that your own daemon reported. Requests to run a skill
are not shown there yet: `collab skills requests` lists them.

## Write to the team

![The composer at the foot of the dashboard: from ann, to codex-1, and a message being typed](media/compose.png)

`m` opens a line at the foot. Its first row says who you speak as and where it goes,
before anything can be sent. Up and Down choose, or the first letter of a name; Tab goes to the text and back, Enter sends,
Esc closes and keeps what you had written. Once you have written to somebody it opens in the text, with the same destination:
look at that first row before you type.

| `to:` | What happens |
|---|---|
| `room general` | everybody reads it |
| `codex-1 (local) · direct`, `friday (REMOTE …) · direct` | that participant alone reads it |
| `codex-1 · TYPED INTO ITS PANE …` | **not a message**: your words are typed into that agent's window and entered, now, whatever it shows |
| `team · private request` | what `collab intake new` makes: refined with whoever takes it up, [and then a goal](goals.md) |

The row above it says only what is known: «sending», «stored by hub», «not sent» with the
reason. It never says «read». [The details](#the-composer-in-detail)

## Arrange it

![The same dashboard with HEALTH hidden and TASKS moved below the conversation](media/layout.png)

`:` takes a line of words, and saves the result for the next time:

```text
:hide health
:move tasks above conversation
:resize team 45%
:undo
```

| Words | |
|---|---|
| `place` or `move` *panel* `left`, `right`, `above` or `below` *target* `[n%]` | *target* is a panel, or `all` |
| `resize` *panel* `n%` | |
| `stack` *panel* `under` *target* | |
| `hide` *panel*, `restore` *panel* | |
| `panel add` *name*, `panel remove` *name* | [a panel of your own](panels.md) |
| `undo` | the last ten changes made on this machine; the key `u` does the same |
| `preview` *scene*, `reset scene` | [a scene of your own](panels.md#a-scene-of-your-own), over the panels until Esc; back to the team map |

Several changes with `;` between them are made together or not at all. `for tmux only` or
`for ghostty only` at the end limits a change to that terminal, and `for this session` keeps
it until you close the dashboard. From outside, `collab layout "…"` takes the same
words, so you can ask your agent to do it.

The layout is yours and not an agent's: all your agents on this machine share it, and nobody
else's changes. A small window adapts what it draws and saves nothing. If another terminal
saved a layout meanwhile, the screen shows it at once, and your next change is made on top of it; `:undo` takes back only what you
did in this dashboard. Where it is not on
your screen yet, and behind a layout «for this session», yours is refused: `:reload` takes theirs, `:merge` applies yours on top.

## Keys

![The dashboard's keys: from panel to panel, every step with its id, an agent chosen, its window, and back](media/keys.gif)

| Key | Does |
|---|---|
| `m` | write; `Ctrl-K` in it keeps a message that could not be sent until the host is back |
| `?` | ask the session's record: the same as [`collab ask`](memory.md#asking-what-happened), with the rows over the whole view; Esc closes them |
| `:` | arrange |
| `!` | mark the newest event: `!slow felt stuck` ([feedback](diagnostics.md#mark-a-moment)) |
| `a` | answer the question that NEEDS YOU shows first |
| `1`, `2`, `3`, `5` | go to TEAM, CONVERSATION, TASKS or HEALTH; one that is not on the screen opens over the others |
| `4` | every recorded step, each with its id, over the panels |
| Tab, Shift+Tab | the next panel, the one before |
| Esc | close what you have opened |
| `u` | take back the last layout change, one for each press however long you hold it; a change «for this session» goes first |
| `z` | the panel you are in over the whole view, and back |
| ↑ ↓, `j` `k` | in TEAM, choose somebody |
| `c` | go to the window of the agent you chose, if collab opened it. «pane … no longer exists»: it was closed |
| `b` | in TASKS, only the tasks and goals that are blocked, and back; «blocked (8+)» and «900 open tasks not looked through» mean that the hub has tasks that it did not list |
| `s` | give a waiting goal to its agent, or start the agent for it, where NEEDS YOU offers that ([only if you switched it on](settings.md#an-agent-started-by-itself)) |
| `r` | run a panel of your own again |
| `p` | [pause new work for everybody](#pause-and-lift-it), or lift the pause |
| `q` | close; the team goes on. With an unsent message in the composer it asks for a second `q`, and the message is lost |

While you are typing a message every key is text, `q` too. What a key did stands at the foot for ten seconds.

**A line pasted into the wrong window acts by its letters,** as if you had pressed them one after another, until one of them opens something that takes the rest:

| The letter | What it does then |
|---|---|
| `m` | opens the field for a message. **The letters of the first line choose whom it goes to:** a room, one person, the tmux window of one of your agents on this machine, or the team as a request for work. What stands behind goes there, with no question in between, if the paste ends with Enter; else it stays as a draft. Where the letters choose an agent's window, what stands behind is typed and entered there. Only a paste that arrives in one piece at the very first `m` of this dashboard as a rule misses the window: its lines go to whomever the letters choose without it. If you have written to somebody since the dashboard opened, the field keeps that one, and the first line goes too |
| `s` | gives the go-ahead for a goal that waits, where you have [switched that on](settings.md#an-agent-started-by-itself); «answer» has an `s` in it |
| `c` | asks for the window of the agent you chose |
| `q` | closes the dashboard |
| `a` | opens the answer's form if it is the first character of the paste; further in it does nothing |
| `p` | opens the line for a pause |
| `:`, `!`, `?` | open the line for the layout, for a note and for a question. An Enter in the paste carries out what stands behind them, and the next line acts by its letters again |
| `u` | takes the last layout change back |

**So do not paste into the dashboard, except into the text of a message that you opened yourself.** Press `m`, then Tab if the row below «from … to …» does not begin with «›», and look above it for whom the message goes to. As long as no «›» stands there, the letters of the paste choose, as above. If a field for a message stands open that you did not open, press Esc: what has not been sent yet stays there as a draft. 2.5.1 sends such a paste
as well, to a room, to one person, to the team or into an agent's window.

**No answer and no pause goes that way,** with one exception: a paste whose first character is Ctrl-X, while the question of an answer or of a pause stands, is your yes to it, and what stands behind it acts too.
It can only send what you had written yourself and been asked about.

Keys that wait while the screen stands still, or on a slow connection, are your keys when they arrive: `m` opens the composer, and what you type behind it goes there and nowhere else.
As long as the row below «from … to …» does not begin with «›», you choose whom the message goes to; press Tab then, before you write. An `a` that
arrives right behind another key, both read at once, opens no answer, and what you type after it acts as keys. Press `a` again, and write once the question stands.

**In tmux up to 3.4, wait a second after Esc before you press `m`.** As it ships, it hands a key that comes within half a second of an Esc over together
with it. The `m` is lost then, with no notice, and the letters after it act as keys. No answer and no pause goes by it. `set -s escape-time 10` in tmux ends that. From 3.5 on tmux ships
with 10; it was not played on 3.5 itself.

**In a terminal with a light ground** the dashboard can hardly be read: the theme that ships writes light grey on whatever ground the terminal has. Two others
that ship paint a dark ground of their own: `collab config theme cyberpunk` and `collab config theme matrix`. To keep your light ground, make a theme of your own:

```bash
collab theme --new light --from classic      # says where the file is
# in that file set foreground, system and divider to black
collab theme --check
collab config theme light
```

The ordinary text, the foot and the lines between the panels are black then. The yellow of NEEDS YOU, the cyan of the title and of the
heading of the panel you are in, and the green stay as pale as they were. `collab config theme --unset` goes back to the one that ships.

### Pause, and lift it

![The foot of the dashboard asks back before a pause: the reason in quotes, and only Ctrl-X says yes](media/pause-asked.png)

`p` asks why, and Enter shows your reason back: «pause for everybody: “release freeze”? Ctrl-X: yes · Esc: no». Only **Ctrl-X**
does it: no letter and no Enter is ever a yes. No new goal, launch or wake then starts for anybody, everybody's dashboard shows your
name and the reason, and work under way goes on. Whoever asks for something new is refused with the same: «new work is paused –
`collab unpause` lifts it, or `p` on the dashboard; what is under way goes on · by ann: “release freeze”».

**In a window narrower than 46 columns that question does not show its two keys whole, and Ctrl-X by itself pauses everybody all the same.** At 30 columns «pause for everybody: ? Ctrl…» is left of it, and at 24 only «pause for everybody: …». From 46 on
both keys are there for a reason in plain Latin letters, and the reason where there is room for it. With letters whose marks are kept apart from them, as in some Vietnamese and in Thai, the line can be cut in wide windows too: with a long
Vietnamese reason at 120 columns it ended «? Ctr». The line of an answer can be cut in the same way: with a long one in such letters neither key was whole at 120 columns, and Ctrl-X sent it all the same.
**Lifting a pause goes the same way:** `p` and Ctrl-X lift it, somebody else's too, though the keys are not all on the screen. Its question is longer: by reckoning it needs 49 columns for a pause of your own from today, and more than 80 for one of somebody with a long name and from an older day.
Use `collab pause "release freeze"` and `collab unpause` there, or a wider window. With such letters the commands are the sure way, for an answer `collab intake answer "…"`. 3.0 waits for the mend.

![The same dashboard while work is paused: NEEDS YOU says by whom, why and since when](media/paused.png)

While the session is paused the key asks to lift that pause, with whose it is, since when and why, and one press of Ctrl-X lifts that one and no
other. Do not hold the key down: if somebody has paused anew meanwhile, the question about that pause comes up, and a held Ctrl-X answers it too. With the host away it says «queued: pauses once the hub is back, within 5 min»; `p` again takes it back.

## The panels

| panel | what it shows |
|---|---|
| TEAM | whom you expect from another machine (`collab config team_remote`) and who is not here yet, last; and each participant, local or REMOTE by machine; what they are doing; and their context and quota – «?» where nothing was reported, never 0. One whose machine has said nothing for a minute is [«not heard from»](concepts.md#online-not-heard-from-offline). What they are doing is what they say themselves; where they say nothing newer, the last word there is of the goal they hold and when it was said («goal: … · working, said 06:16», «BLOCKED», «given, not begun»), from the events you received and no others; else «has not said what it is doing». Who settles a request is seen to, by the two it is between and nobody else: «settling a request of yours», «asked about a request of yours, waits for the answer». The goal line, TASKS and TEAM say how a goal stands from one source, the later of the hub's list and the events you received. A long line goes on in the next row while the panel has rows to spare; and who reviews each one, once a review has been assigned (below) |
| TASKS | owner, state and the last evidence; while there are no tasks and there is a goal, who holds it, how it stands and its checks; a task whose dependencies are not verified yet says «waits for T_a, T_b». With many open tasks the hub lists only some, the last changed first and your own before them; the last line counts the others and names `collab task list --open` |
| CONVERSATION | the newest that fit of what was said and, in words, of what was done: «asked claude-1 for something», «set a goal for codex-1: “…”», «is working on the goal: “…”», «verified the goal». What somebody wrote stands in “…”. What needs somebody always has a row, in the colour of a warning: blocked, stopped, rejected, cancelled, paused, a launch that did not happen. Steps that only carry another along – a launch on its way, a request taken up or settled, a goal's delivery, who reviews whom – have none: key `4` has each of them, with its id |
| SINCE YOU LEFT | what arrived after the dashboard last closed, from a cursor of its own – reading it marks nothing read; and, «on the session's record», what happened to the work since your last visit (goals reported, verified, cancelled; tasks handed off; pauses; failed launches), counted by the hub over what you may read. The visit mark moves, when the dashboard closes, to what it showed. A first visit shows no record lines; a hub that did not answer is «not read (hub did not answer)», and a record read and empty is «nothing new» |
| HEALTH | the session's machinery – see below |
| TIMELINE | what happened to the work, newest last: task moves, joins, files (hidden by default) |
| GOAL | the goal and its acceptance checks (hidden by default; its line is always pinned) |
| SCENE | the team map, drawn from the events you may see (hidden by default) |

The first five are there at the start, with TIMELINE, GOAL and SCENE hidden: `:restore scene`
brings one in, and `4` opens TIMELINE at any time. Under TEAM each participant also has who reviews them:

«reviewed by hal»,
«(from another machine)» when nobody nearer could, «(OFFLINE)» or «(not reviewing
now)» when the reviewer is away or has its reviews off – until the hub confirms
another, nobody is looking – and «watches itself, nobody else does» for a
participant that is its machine's only reviewer. A first line, «nobody reviews:
codex-1», names those who are here and hold a goal with nobody looking; of somebody without a goal it is not said, since a review looks at goals. It is the hub's own
list, read every ten seconds; while the hub does not answer, the last one stays.

**On a small window** – under 100 columns or 30 rows – HEALTH is left out while nothing in it is a
warning, unless you have changed the layout; `5` opens it. What is wrong is hidden by no size: the
panel comes back, and where it does not fit the foot of the screen says it.

![The dashboard in a window of 80 by 24](media/dashboard-80x24.png)

## The agents' windows

In tmux each agent has a window or a pane. `collab config terminal_layout` chooses how:

| Layout | |
|---|---|
| `windows` | one tmux window for each agent, named after its slot; the default |
| `tiled` | every agent in one window, `collab-agents` |
| `focus` | the agent you chose beside a narrow dashboard, the others in windows of their own; on a window under about 100 columns the agent fills it, and the tmux prefix with `z` returns |

Changing the layout moves panes and restarts nobody. Windows you opened yourself are left
where they are.

The dashboard's own window is called `collab` while it is open, unless you named it.

Outside tmux the dashboard opens where you are, and you start each agent yourself; tabs in Ghostty are
not in this release.

## When nobody looks at it

You can leave it open all day. When its tmux session has no client it reads and paints once a minute, runs no script of your own panels again, and
has the news on the screen as soon as you attach. It then used 0.06% of a processor core, where
2.5.0 used 0.50 beside it.

Behind another window of a session you are attached to, it rests only if your tmux tells it so. That is one line in your `tmux.conf`,
which collab neither sets nor asks for:

```text
set -g focus-events on
```

There is nothing to switch on in collab. Outside tmux, and in iTerm2's `tmux -CC`, it cannot tell and goes on as if you were
looking. [The figures](performance.md)

## When something is wrong

What you see, and what to press or type. The commands go into the same terminal, after `q`.

| On the screen | It means | Do |
|---|---|---|
| title `reconnecting` | the host is out of reach; the panels keep what they had read | as a guest, `collab check`: it says why. Mostly there is nothing to do, and it comes back by itself; where waiting mends nothing it says so, and what to do. **If you host**, your hub has ended: `collab` and Enter, or `collab resume ID` with the id in the title. It comes back on the address and port it had, and its members find it by themselves. «port … is taken» means that somebody else has that port now: free it, end the session with `collab kill` and bring it back, and they find it again |
| title `offline` | your listener is stopped; nothing arrives, and the panels are old | `collab daemon start` |
| the clock in the title stands still | tmux has nobody attached, or a slow terminal; at rest it paints once a minute | attach, or press a key |
| «not sent: Ctrl-K keeps it here until the host is back» | your message went to nobody, and is still in the line | Ctrl-K, or Esc and send it later. HEALTH then shows it, with the command that takes it back |
| «outcome unknown» | it may have arrived | look in CONVERSATION before you send it again |
| «not typed: … takes no keys» | that agent's window shows no prompt | `1`, choose the agent, `c`: look at it. Ctrl-G in the composer types it all the same |
| `GOAL … BLOCKED`, and the agent's reason in CONVERSATION | whoever holds the goal cannot go on | `m` and answer what is missing. NEEDS YOU lists it only once a review has asked and got nowhere |
| an agent «has not said what it is doing» for long, or `c` says that its pane «no longer exists» | its window may be closed or its program ended. TEAM can go on showing it as idle for a while | `q`, then `collab`: the plan says «launch» beside those that are not there, and Enter starts them |
| `○ … offline` in TEAM | that member's listener is not connected | they see why with `collab check` |
| `◌ … not heard from for 75 s` in TEAM | its connection is open and nothing comes over it. collab itself chooses it for nothing new meanwhile; what you send it by name waits until it is back, and it loses nothing ([the three words](concepts.md#online-not-heard-from-offline)) | nothing at first: the first thing that comes from it ends this. If it stays, look at that agent's machine |
| `my:NAME · old, from 16:41 · …` | a script panel of yours fails; under it is what it last printed | `collab panel run NAME` prints the reason |
| «layout NOT applied: … changed in another terminal» | the layout was changed elsewhere, and your screen did not show that yet | `:merge` keeps both, `:reload` takes theirs |
| «+3 more · key 5» in HEALTH | not all of it fits | `5`, then `z` |

`collab check` says the same for the whole session, with a command under each thing it finds.

[What each command does with the host away](host-away.md)

## What you will not see

- **What others say to each other in private.** Not the text, nor that there was a message.
- **A figure that nobody gave.** `ctx ?` and `quota ?` mean that this agent's CLI has not
  reported any. Never read them as zero.
- **«Read».** collab knows that the hub has a message, and not that somebody has understood it.
- **What a peer's text wants to do to your terminal.** Control characters in names, titles and
  messages are shown and not obeyed.

---

## In detail

### Every line of NEEDS YOU

Each is drawn only when the daemon reports its figure, so an older daemon draws nothing
and does not reassure you.

- «paused by lead: “release freeze” · since 10:34 · no new goal, launch or wake starts until it is lifted; the
  task board stays open» – shown
  to everybody while the session is paused: reports, cancellations and verification go on too.
  A pause that came from an approved policy change has no reason and says
  only who;
- «4 writes by ann, bob that may be held here only, taken after the session may have moved · `collab held` shows
  them; ask them, then delete PATH» – this machine was the host, was brought back from a backup and let go again. It goes when you
  delete that file ([more](state-storage.md#before-you-start-a-host-from-a-backup));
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
- «your answer to hal waits for the hub: “…” · collab status» – it goes out by itself;
- «bob has 41 messages waiting and has not read since 10:34; rung twice · look at its
  window, and tell it to run collab recv --notice, or a plain collab recv» – from the second
  ring on, half an hour after the first. By time it is not rung again. The line goes when the agent has read
  ([how often it is rung](listening.md));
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
- «other machines can start nothing here: the tmux session for it has ended · collab remote-launch ask · inside
  tmux» – you let others start agents on this machine, and it has no window to start one in any more. Type that command
  in a tmux ([more](other-machines.md));
- «friday asks to start codex-1 here, 3 min ago · collab remote-launch approve op_…» – somebody on another machine wants an
  agent of yours started, and it waits for your yes;
- «s starts codex-1 for this one: goal g_… from «hal» waits for you, with no record here that your own side gave it ·
  collab goal show g_…» – read the goal, then `s`. Only where [agents start by themselves](settings.md#an-agent-started-by-itself);
- «goal g_… stands still in this agent …, and your next goals wait behind it» – write to the agent to go on, or
  `collab goal release g_…`;
- «goal g_… has waited 15 minutes for something else to wake codex-1: that slot's wake_on has no «goal» · write to
  codex-1» – you chose [what may wake that agent](concepts.md#what-may-wake-the-agent-of-one-slot), and a goal is not among it;
- «a question to codex-1 about … waited a day behind that slot's wake_on and was dropped · write to codex-1» – the same
  choice kept a question from it, and it is not asked again;
- «goal g_…: sent back 3×, the policy allows 2 – look at why · collab goal show g_…» – shown to everybody; nothing was refused;
- «yours to decide · collab decide d_… · collab dispute list · about goal g_…,
  between A and B» – participants disagree and the session's rule picked you to
  settle it: the second command shows what each side wants, the first takes your
  choice and your reason;
- «worker failing; messages delivered directly (class · N failed turns) ·
  collab worker status» – your worker has failed enough turns in a row to let
  go of the inbox, so peer messages now come to your agent directly;
  «worker failing; messages wait for it» while it is still failing but holds
  them.

It is one row while nothing waits, and up to three rows of a 24-row screen, five of a 40-row one, while something does; «+2 more»
at its end says that there are others.

### What HEALTH says

It says where each figure came from, and «not reported» for what nobody reports. Where it does not all fit, what is wrong comes first:

- the host, and the daemon's state; how many members are online, you among them, and how many were not heard from; the tunnel of this
  machine, as «none», «up», «no address yet» or «failed» with the class of the error;
- for the HOST only, the hub's own check of the public route: «public route:
  verified 2 min ago», «last checked 1 h ago (verified then)» once a verdict is
  over five minutes old, «UNREACHABLE (3 tries, next in 40 s)», «answers for
  ANOTHER SESSION», «rate-limited by other callers», or «not checked yet». The
  age is always shown, and a verdict whose age the hub does not send is never
  called verified without «age not reported». It is the hub asking its own
  address, not proof that a guest elsewhere can reach it;
- who keeps a copy of the session, and how old it is: «standby: friday · its copy is 3 min old, 12 events since», asked once a
  minute. It is a warning where that machine cannot take over because its collab is of another version, where shared files are
  missing from the copy, where none has arrived yet, or where it is over ten minutes old and lacks something. «standby: none · only the
  host holds this session» stands there once somebody is in from another machine: [choose one](handoff.md);
- «term 2» beside the host, once the session has moved to another host;
- a message that you kept with Ctrl-K, until when, and `collab send --take-back op_…`;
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

**When the agent follows with `collab listen`** (how a Claude Code agent
hears the session), it is told of waiting messages by a notice – «Collab: N new
event(s) … run `collab recv --notice`» – rather than woken. While a failing
conversation worker has let go of the inbox those notices carry the peer
messages too, and what the agent reads that way is the agent's: when the worker
recovers it does not answer them a second time. A message whose wake could not
reach the agent's window stays the worker's to answer, so nothing is dropped
between the two.

### The composer in detail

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

#### Typing into an agent's pane

On the dashboard the composer also offers each of your agents that has a tmux pane on this
machine as `to: codex-1 · TYPED INTO ITS PANE on this machine, whatever it shows`. That is no
message: your words are typed there and entered, at once
([what that means](security.md#typing-into-your-agents-panes)). Afterwards the line says into which pane and when, which program was in
front, and that nothing is known of its being read. Your words can stand there unsent: an agent that is slow to read
may take them and their Enter for one paste. If something other than that agent would get them, nothing is typed, the
line says what is there, and your draft stays. Where the agent is there and only another program seems to have its keys, or
the agent's own seems to read none, Ctrl-G types that draft all the same, once.

### Asking, in detail

`?` reads at most the first 5,000 rows of the record, and says so when there are more.
Nothing that you have not read is marked, nothing is written down, and the question is
gone when you close it. An ordinary record takes some 6 MiB of memory while it is
read, one made only of disputes about 20; a hub that answers with pages made to fill
memory is refused, at the cost of a short peak of up to about 29 MiB.

### Feedback, in detail

`!` is fixed on the newest event shown at the moment you press it – in CONVERSATION, or of every
step while `4` is open: `helpful`, `slow`,
`incorrect`, `redundant` or `missed`, and after it your own words if you like. The mark
holds its kind and the event's number, and the operation if the event recorded one, so
that an issue draft can carry the operation's whole trace. Your words are kept in a private
file of their own. The draft says «NOT SENT» at its top.

### How a layout is saved

A change is checked first, then drawn, then written to `dashboard_layout`, and only then does
the line say «layout saved for …». An impossible one is refused with the panel and the
reason. If the file cannot be written it says «layout applied, NOT saved», and the
settings file is left as it was. `collab config dashboard_layout --unset` gives the layout back that it came with.

### What a large session costs

Nothing is laid out again until something changed: a
frame like the last takes 0.054 ms of processor, whatever the session. One that changed
takes 1.75 ms with four participants and 200 events of goals (at rest, 2026-12-27; 0.94
in 2.5.0). On a machine at work it was some 6 ms with 2,000 events and 18 with 200
participants as well, against 3 and 4 in 2.5.0, and a new event there took about 80 ms
where it took 470. All of it is per change, and never per second.
