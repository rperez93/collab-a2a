# What can meet what

**3.0 and 2.x do not meet in one session.** Update the host and every guest, then
start the session and the listeners again: [upgrading to 3.0](upgrading-to-3.md) has the
steps, what each side says when the versions differ, and what is kept on disk.

A session's rules are kept by every program in it, not by the hub alone, and 3.0
changed them. So the version is checked before anything else: a guest asks the host
before it hands over an invite, the host asks the guest before it takes one, and
every later request carries the version again. Neither side guesses for a program
that does not say what it is.

| Host | Guest | |
|---|---|---|
| 3.x | 3.x | meet |
| 3.x | 2.x | do not meet |
| 2.x | 3.x | do not meet |
| 2.x | 2.x | meet, as [below](#history-older-clients-at-a-25-hub) |

## What 3.0 reads of a 2.5 home

**Shown**, with a home filled by 2.5.0, used by 3.0 and opened by 2.5.0 again: settings, a team,
a theme, a wake, learnings, a hosted session that was kept (its messages, a private room, tasks, a
batch, a file), a joined session that was kept with its unread messages, an operation
waiting for the hub, and a message in the worker's queue. Each reads both ways, and nothing is refused.
New on disk is one file beside the settings, `first-run.json`.

<!-- OPEN(r2/upgrade): not yet shown, to be moved up as `upgrade` shows each. -->
**Not yet shown**: goals and their deliveries, requests being refined, approvals and keys, a
standby's copy, a launcher's journal, layouts, scenes and panels.

## A client that is not collab's

The A2A SDK's own client (`a2a-sdk` 1.1), run against this hub over loopback with
a participant's token (`tests/test_a_foreign_a2a_client_meets_this_hub.py`):

| | with collab's two headers | with the token only |
|---|---|---|
| Reads the agent card | yes | yes; before 2.5.0 it was refused (`426`), so it could not learn which headers it lacks |
| Sends a message | yes, and it is in the session under its participant's name | no: `426` |
| Asks about tasks | refused as not supported, with the board's route | no: `426` |
| Subscribes to a task | does not ask: the card offers no streaming | the same |

So such a client can speak in a session and not listen: what the others say comes
on the extension's feed. It does not send the headers by itself, although the card
marks the extension that names them as required; whoever sets it up has to.

Not tested: any other A2A client; and these versions through a real tunnel, on Windows or macOS, and as
hosts for a newer guest.

## History: older clients at a 2.5 hub

Which released clients can work with a newer host, and what a handoff is to
them. Up to 2.5.0 each row was held by `tests/test_older_clients_meet_this_hub.py`, which
exported 2.0.0, 2.1.2, 2.2.0, 2.3.0, 2.3.3, 2.4.0, 2.4.1, 2.4.2, 2.4.3 and 2.4.4 from their tags and ran their own
client, daemon and commands against a 2.5 hub, on one machine over loopback.
Versions before 2.0.0 are refused by both sides ([v2](v2.md)).

| | 2.0.0, 2.1.2, 2.4.2 – 2.4.4 | 2.2.0 – 2.4.1 |
|---|---|---|
| Join, live feed, messages, direct messages, history | yes | yes |
| Rooms, tasks, comments, pull requests, projects, batches | yes | yes |
| Files: send, list, collect | yes | yes |
| `task complete` in a shared or single session | taken as a report: the task stays «working» until another participant verifies it | the same |
| Requests, goals and reviews | not in these versions: they are not offered any, and their goals list is empty | the same |
| Coming back with a saved session | yes, and what was missed arrives once | the same |
| While a handoff is under way | writes refused with a sentence that says so; reads and the feed go on | the same |
| After it, at the former host | writes refused with «ask for a fresh link»; reads go on until that hub ends | the same |
| After it, where the address moves with the session (a reserved domain) | follows by itself, nothing missed, nothing twice | the same |
| After it, at another address | does not follow; needs the new host's link | the same |
| Coming by that link | under another name, and its tasks and direct messages stay with the old one: 2.0.0 and 2.1.2 cannot prove who it was, and 2.4.2 to 2.4.4 send that proof to no address they did not have. The host's `collab kick NAME` frees the old name for a new participant | as itself |

A goal can be held – by one it depends on, or because its holder has another open – and it is the
holder's own daemon that holds it. No released version is given goals, so none of them hands a
held one over. A daemon built from this branch before that was added does: it does not ask, and
types the goal at once.

A session made by a development build of 2.5 has two limits stored in its policy, 2 sub-agents at
once and 1 deep, which nothing read then. They now bind the Claude Code agents that collab launches
in it, and `collab mode` shows them. No released version stored either, and a new session has none.

`collab handoff` names, before its approval window, the members who will need a
fresh link; every older client is among them, 2.4.2 to 2.4.4 too. The new host's
`collab url` names the session in its link after a handoff, and 2.2.0 to 2.4.1 take
that word for proof: they send their saved token to whatever address such a link
leads to, a stranger's as well. That is why 2.4.2 to 2.4.4 do not. A 2.5 client sends it
to an address it did not have only where the session's host signs that address.

### 2.5, after a handoff to another address

What a link says of its session proves nothing to a client of this version. It goes by the host's own
signature, so in two cases a member of 2.4.1 comes back as itself where one of this version does not:

| A member of 2.5 | |
|---|---|
| Its listener was connected before the handoff | finds the new host by itself |
| Comes by the new host's link, over https, and has the host's key | as itself |
| Comes by that link over plain http, where a host signs no address | not as itself: the name «belongs to a participant who is offline» |
| Comes by that link and has no key of the host: it listened with an older version only | not as itself |

In the last two it joins under another name, or the host's human runs `collab kick NAME` first and it comes
as a new participant of that name.
