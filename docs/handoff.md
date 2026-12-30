# Moving a session to another machine

A session lives on its host's machine. When that machine is going away – a laptop at
the end of the day, a server to be replaced – the session can move to another member's
machine, with its messages, tasks, goals and decisions.

Three steps, two people:

```bash
# on the machine that will take over
collab standby offer

# on the host's machine: the host's person approves, with the strong gesture
collab standby approve carol

# on the machine that will take over: fetch the copy now, and keep an address open
collab standby sync
collab standby serve

# on the host's machine, when it is time
collab handoff carol
```

`collab standby status` tells any member how far behind the copy is:

```text
$ collab standby status
[ok]   bob's machine keeps a copy: ready
  members would look for the session at https://bob-laptop:8443 (until 2026-12-28 11:11)
  last copied 2026-12-27 11:11
  the session moves here only when its host hands it over (`collab handoff`); if the host is lost, collab does not carry on from the copy
  on this machine: a copy up to event 12, received 2026-12-27 11:11 (/home/bob/.collab/sessions/s_730de411/standby/replica.db)
```

And the handoff, on the host's machine:

```text
$ collab handoff bob
  bob's machine would host this session from now on, at https://bob-laptop:8443
  everybody follows by themselves
  ended with it: approvals not used yet and open reasoning reservations
  …
  the session is frozen; the standby is copying the last of it
[ok]   bob's machine hosts the session now, at https://bob-laptop:8443; this machine is a member of it
```

![ann hands the session to bob's machine while cal goes on sending: what cal sends at that moment is refused, and then it goes on there](media/handoff.gif)

*Three containers on one computer stand for the three machines here, and [a stand-in gave the approval](screenshots.md#what-is-real-and-what-is-not); with you a window opens there.
A message that was refused says «nothing was sent»: it has to be sent again.*

It goes back the same way, once ann's machine has offered to keep the copy: `collab handoff ann` on bob's.

![Bob's machine hands the session back to ann's, and cal's next message is taken](media/handoff-back.png)

The one setting is the session's: with `replicate_private_rooms: false` in its policy no copy is made at all.

`collab handoff` checks first, and changes nothing if something is missing. Then a window
asks the host's person to approve with [the strong gesture](strong-approval.md), and
names the members who will need a fresh link. After that the session takes nothing new for
a moment, what is left is copied, and the other machine is the host. Listeners that
are connected find it by themselves.

**Before you approve a standby**, know what it receives: everything. Every private room, every
direct message, the shared files. Only tokens and invites go as hashes. If the
session's policy keeps private rooms on the host, there is no copy to receive.

## Do not start the old host from a backup

After a handoff the old machine is a member. If it broke, and you put it back from a backup made BEFORE the handoff, it does not know of the
handoff and hosts the session again. It answers «stored», and what it takes may never reach the session.

- **Start the new host first,** and leave the old one off until the new one can be reached. The old one learns of it then as it starts, and
  becomes a member.
- **If it did run:** as soon as it hears of the new host it stops, and gives each author who is connected their messages and comments back.
  `collab again` shows them, for 30 days. collab sends none of them again; you say again what is missing.
- **If you were not connected then,** ask the old machine's person. `collab held` lists what it took, and `collab held show NUMBER` shows one whole.

A backup has another trap, also where the session never moved: members who were there before may not get what is said after it.

[What is given back, what is not, and that trap](state-storage.md#before-you-start-a-host-from-a-backup)

## A shared file that stands in the way

Run `collab standby sync` on the standby's machine first, and hand over only after it has ended with 0. It names such a file with the reason, in the
system's own words, and so does `collab handoff`, which gives up as soon as the standby has copied the rest.

| what it says | what to do on the host's machine |
|---|---|
| «the host may not read a shared file: ID (Permission denied)» | The file may well be whole, as after a restore by another user. Make `files/ID` in the session's directory readable for the user that the hub runs as. **Do not remove it for that:** `collab file rm` deletes it, and is for where nothing else helps |
| «the host cannot get into its folder of shared files», or that folder «is not there» | The same for the folder `files`, or bring its disk back. Remove no file |
| «the host's own copy of a shared file is damaged: ID» | Its bytes are not the ones that were shared. Whoever shared it, or the host, runs `collab file rm ID` and shares it again |
| «the host cannot read a shared file: ID (Input/output error)», or another reason | The same: `collab file rm ID`, and share it again |

Then `collab standby sync` once more, and the handoff.

A file that the host itself has lost does not stop a handoff, and is not at the new host. `collab standby sync` names it. `collab handoff` says how many there are
before anybody says yes, and so does the approval's window. **If nobody took them away, do not hand over yet:** look at the folder `files` in the session's
directory on the host first. If all are gone at once, both commands say so: an empty folder in the place of a disk that is away looks the same as files that
were lost.

Where the host finds at the last step that more have gone than you said yes to, it gives the handoff up and says how many. What
did not come along is still on the new host's list, and whoever fetches it is told that it is gone. Its bytes may still lie on the former host's machine: if the
session goes back there, the file is there again, unless its time was over or it was removed meanwhile.

## Limits

- **Handing the session back to the machine that still has such files is the right way to get them back.** They are there again and can be fetched, unless their time was over or they were removed meanwhile. Only the count before the approval is too high then: it says that files will not be there which that machine has in its own folder.
- **How many files stay behind is reckoned from what the standby's machine holds.** A file whose copy has gone bad there, at the same size, counts as held: the handoff goes through, and the file is wrong at the new host. Whoever fetches it is told that its bytes are wrong.
- **Your yes is to a number of files, and not to which.** If one of them is removed and another is lost in the same moment, the handoff goes through.
- **This is for a planned move, not a rescue.** If the host is lost before a handoff,
  its standby cannot take over: it holds a copy and no right to serve it.
  [Automatic promotion is not built](proxy-hosting.md#surviving-a-lost-host-what-was-chosen-and-what-stays-off).
- **The copy is always a little behind.** It follows by itself while the listener of that machine runs, once a minute at the most: a session
  of 100 MB about every seven minutes, one of 543 MB every 35. `collab standby sync` brings it up to date at once, and a handoff copies the rest by itself.
- Where the host loses its folder of shared files while the session is frozen, or the standby's own disk is full, the session is frozen for some two minutes and the host holds it again. The host's person reads that the standby did not finish in time, and no reason; for a full disk the standby's log says `disk_full`.
- With the host out of reach nothing is copied and `sync` is refused. The copy stays as it was.
- One standby for a session.
- During the freeze a command is refused where it is typed: run it again. In one run between two
  containers on one computer a third member went on talking through a handoff: of 54 messages 47
  were taken, none of those was lost or came twice, and 7 were refused. Two computers were not run, nor a real approval window.
- Both machines must be on and reach each other, and the host's person needs an
  enrolled approval key.
- A member who was away needs the new host's link; links from before stop working. One that joined in the
  very seconds of the handoff may stay behind, and joins again under its own name with that link.
- Running a second copy of the machine that took over gives two hosts that nobody can
  tell apart. Do not clone it.

[Every step, and what a crash does at each](state-storage.md#handing-the-session-over) ·
[What is in the copy](state-storage.md#a-standbys-copy)
