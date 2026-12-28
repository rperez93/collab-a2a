# Upgrading to 3.0

**3.0 does not work with 2.x.** A 3.x host refuses every 2.x guest, and a 2.x host every
3.x one, before a token or an invite has been sent. Nothing translates between them. The
host and every guest of a session move together, or all of them stay.

What you have on disk is read as it is: settings, your team, kept sessions, what was
waiting to be sent. There is a [way back](#going-back-to-2x).

**2.5.0 and older, installed from PyPI, take 3.0 by themselves**, without asking and in the middle of `collab host` or
`collab join`. That command then ends with «collab was updated from 2.5.0 to 3.0.0: nothing was started, and nothing was
sent – run the same command again». To choose the moment yourself, be on 2.5.1 before: it asks first.

## Moving a session

Agree on a moment with everybody in the session, and update each machine:

```bash
collab update
```

2.5.1 says what the step means and asks; without a terminal it takes
`collab update --major --yes`, and an agent asks its person first. [Older versions](#what-collab-update-does) take it without a word.

An update changes files and not running programs: a hub and a listener that were
running go on as 2.x until they are started again.

**On the host's machine:**

```bash
collab kill                  # ends the old hub and its listener, keeps the session and prints its ID
collab resume ID             # the same session, on 3.x, on the address and port it had, with a new invite
```

Not `collab host --resume`: that one takes a free port, and the guests' saved address then leads nowhere. Where the
old address is not this machine's any more, `collab resume` starts nothing and says how to go on.

**On each guest's machine**, where the session came back at the address it had:

```bash
collab daemon stop
collab daemon start          # connects as who you were, with your name and history
```

A listener that is started before its host has moved waits, says why, and connects by
itself once the host is there.

**Where the address is another one** – a tunnel without a reserved domain, a port that somebody took meanwhile – the guest needs the new link. By a plain `http://` link
collab cannot prove who comes back, so the name is held for its old owner, and the host frees it:

```bash
collab kick bob                     # at the host
collab join NEW-LINK --name bob     # at the guest: a new participant of that name
```

Bob's earlier messages stay in the session; tasks and direct messages of the old bob stay with the
old one. By an `https://` link, a guest that has the host's key is meant to come back as itself, as in 2.5; that
was not run across this step.

The first command on 3.x that looks at a session says all this once, with the way back to the version that was on this machine. It asks the hosts of up to five kept
sessions, for two seconds, names each that still runs 2.x, and says how many it did not hear. `COLLAB_FIRST_RUN=0` turns that off.

## What each side says

| Who | What they read |
|---|---|
| A guest of 2.5.0 or older at a 3.x host | «this host requires a newer Collab protocol (3); upgrade your Collab installation before joining» |
| A guest of 2.5.1 at a 3.x host | «this host runs Collab 3.x and this machine 2.x, which do not work together; ask for a session hosted with 2.x, or upgrade this machine – 2.x sessions are then out of reach, so an agent asks its person first – with `collab update --major`» |
| A 3.x guest at a 2.x host | «whoever answers there says that this session is hosted with Collab 2.x; this machine runs Collab 3.x, and the two do not work together. If its person confirms that, by another way than this address, have it updated. Do not put an older collab on this machine on that word» |
| A 3.x member at the protected entrance of its 2.x host | «this session is hosted with Collab 2.x and this machine runs Collab 3.x, which do not work together; either its host and every guest upgrade to Collab 3.x, or this machine goes back to Collab 2.x for it: …», with the command for that install |
| The host's own person, while the old hub still runs | «the hub of this session runs on this machine and does not speak the protocol of this collab» and the two commands above |
| `collab status` of a listener at a 2.x host | «whoever answers for the host says that it runs an older collab, which does not work with this one»; at its protected entrance «the host runs …» |
| `collab check` there, which an agent runs on a loop | «whoever answers for the host of this session says that it runs Collab 2.x, and this machine runs 3.0.0, which do not work together: waiting mends nothing», and it ends with status 1 |
| `collab check` where the listener was started before the update | «the listener still runs as 2.5.0, and this collab is 3.0.0: what you send is refused» |

Run with 2.0.0, 2.1.2, 2.2.0, 2.3.0, 2.3.3 and 2.4.0 to 2.5.0, each from its tag, as host and as guest, on
one machine (`tests/test_two_majors_refuse_each_other.py`).

What a 2.x host itself tells a 3.x guest is wrong in every release up to 2.5.0: that the guest should upgrade, or that
it advertised no version. 3.x asks first and says its own sentence, so you should not see it. If you
do, it is given as what the host said.

## Going back to 2.x

**First make sure that the host does run 2.x, from its person and by another way than the address you reach it at.** Which version a host runs is signed by
nobody, and somebody in between who says «2.x» would have you install a version with known faults. So a refusal names the command only
where the answer came over the host's [protected entrance](local-routes.md).

For a session whose host stays on 2.x, go back to it with the command for your install:

```bash
cd / && python -m pip install 'collab-a2a<3'
pipx install --force 'collab-a2a<3'
uv tool install --force 'collab-a2a<3'
git checkout v2.5.1 && ./install.sh          # in a checkout
```

**That is 2.5.1, the last release of 2.x. Not 2.5.0:** it and the older ones take the newest release at the next `collab join`,
which is the command that joins the session you went back for.

The `cd /` is for whoever types this in a repository: Python looks for its own modules in the folder you are in first.

Stop what runs first (`collab daemon stop`, and `collab kill` on a host), and start it again afterwards: a listener that still
runs would start the older version in a way it does not know.

## What is kept

2.5.0 filled a home, 3.x ran in it, and 2.5.0 opened it again
(`tests/test_a_home_of_2x_goes_to_3x_and_back.py`). 3.x changes none of these in a way that 2.5.0 cannot read, so it
makes no copy of them.

| What | Under 3.x | Back on 2.5 |
|---|---|---|
| Settings, your team, themes | as they were; not rewritten for being read | the same |
| A kept session you host: messages, rooms, tasks, batches, files | there | there, with what was added on 3.x |
| A kept session you joined: your name, your token, unread messages | there | there |
| Messages and operations waiting to be sent, the worker's queue | read | read |
| A wake you set, what you recorded with `collab learn` | there | there |
| Goals and what a machine keeps of them, requests in refinement, approvals and their keys | there | there, and work on them goes on |
| Who reviews whom and what was found, disputes and decisions | there | there |
| Offers that wait for your consent, permissions to launch from another machine | there | there |
| A standby's copy of the session, a station's slots and its journal of launches | read | read |
| A dashboard layout with its history, a panel and a scene of your own | as they were | the same; `collab layout undo` takes back a change made on 3.x |

Two things could not be had for this: a key and an approval made by a real gesture on Windows Hello or a passkey – a
stand-in made those – and a second computer: both machines were folders on one.

3.x adds one small file beside your settings, `first-run.json`: the note that you have been told. 2.x does not look at it.

**Agent windows in Ghostty.** `--terminal ghostty` is refused, with status 2: «Collab opens no agent windows in Ghostty: run it in tmux
there, or choose none and start each agent yourself». A `terminal_backend` of `ghostty` saved by 2.x is read as `none`: it opened no window;
and the `ghostty` that 2.5 wrote beside `tmux` in `terminal_layout` is read past.

## What `collab update` does

| You have | |
|---|---|
| 2.5.0 or older, from PyPI | takes the newest release without asking, at `collab update` **and at the start of `collab host` and `collab join`** |
| 2.5.0 or older, a checkout | asks, or tells you to run `git pull`; either takes whatever the branch is at |
| 2.5.1 | stays where it is, and goes to 3.x only on your yes at a terminal or with both words, `--major --yes` |
| 3.x | takes a newer 3.x at the start of `collab host` and `collab join` when it is installed from PyPI, and from a checkout when you say yes. It never takes 4.0 unasked |

**A command that has updated collab does not go on as the old one.** Within 3.x `collab host`, `collab join` and `collab
start` start again by themselves, once, with the words you typed, and say so on stderr. A bare `collab` ends there, since it
has asked you something already: «collab was updated from 3.0.0 to 3.0.1: nothing was started, and nothing was sent – run
the same command again». So does every command that went from 2.x to 3.x. It exits with status 75, which is no failure of the
command: a script may run the same line once more. An update that changed nothing holds nothing up.

A hub and a listener that are running are not touched by an update. They go on as the version they were started with,
the status line names it, and the new one is there when they are started again.

To stay on 2.x, be on 2.5.1. It gets no further releases: what is mended from now on is mended in 3.x.

## A standby and a handoff

A session is not handed over between the two. A standby on the other version is not enrolled, and one that was enrolled before
the update gets no more of the copy. `collab handoff` stops at its first check, before the approval window, and the
old host goes on as the host. A 3.x host shows such a standby as «other_version»; a 2.5 host still shows it as «ready» and finds out at the
handoff, where it says «it does not answer as a standby».

Update both machines, start the host, then run `collab standby serve` on the standby again.

## What collab wrote into other programs' files

The status line in Claude Code, the Antigravity CLI and tmux goes on working as 2.5.0 wrote it. No command and no flag of 2.5.0
is gone, so a wake or a script of your own that calls collab still does. Skills that were installed as copies are the old text until they
are replaced; `collab update` does that, and by hand it is `collab skills install --force`.

## A client that is not collab's

The two headers it sends beside its token change: `Collab-Protocol-Major: 3` and `Collab-Version: 3.0.0`, or a later 3.x. A client
that somebody set up by hand is answered `426` until they change them. The agent card names both ([SPEC](../SPEC.md)).

`/join` answers with the token and no snapshot; ask `GET /snapshot` next. In `/participants` and `/snapshot` a task or a project has no `detail`,
its description: a task has `last_line`, the end of it, and `GET /tasks` and `GET /projects/{id}` have the whole. At most 1,000 open tasks
and 200 projects are listed, and `tasks_more` and `projects_more` say how many there are besides; `GET /tasks?task=ID` has any one of them. In a very large
session the members' rows and the rooms are cut too ([SPEC](../SPEC.md)). A chat's `body` is at most 80 KiB, the name of its room or thread 200 characters. `collab who --json` shows
what `/participants` sends.

## The shared proxy

One proxy serves every session of a machine and may be of either version. It passes requests on and
asks for no version: through it a guest reaches a hub of its own version, and is refused by the other in the words above.

<!-- PLACE KEPT: a member that knows its host's protected entrance, on a local network. Written when that change lands. -->

## Not in 3.0

- A tab in Ghostty for each agent: agent windows are opened in tmux only.
- Offering a goal that cannot be delivered to somebody else: whoever gave it is told `stopped` with the reason, as in 2.5.

## Not run

A tunnel or a reserved domain, an update downloaded from PyPI, macOS, Windows.
