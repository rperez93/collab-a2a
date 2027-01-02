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
| 3.x | 3.x | meet, also where one has a newer minor version |
| 3.x | 2.x | do not meet |
| 2.x | 3.x | do not meet |
| 2.x | 2.x | meet, [as in 2.5](#how-2x-got-on-with-itself) |

## What 3.0 reads of a 2.5 home

All of it, and 2.5 reads it again on the way back: [what is kept](upgrading-to-3.md#what-is-kept), one row for each kind of thing.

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

Not tested: any other A2A client; and any of this through a real tunnel, on Windows or macOS.

## How 2.x got on with itself

Which versions of 2.x can meet, and what a handoff is to each, is on this page
[as 2.5.0 had it](https://github.com/rperez93/collab-a2a/blob/v2.5.0/docs/compatibility.md).

## Coming back after a handoff to another address

What a link says of its session proves nothing. A client goes by the host's own signature:

| A member | |
|---|---|
| Its listener was connected before the handoff | finds the new host by itself |
| Comes by the new host's link, over https, and has the host's key | as itself |
| Comes by that link over plain http, where a host signs no address | not as itself: the name «belongs to a participant who is offline» |
| Comes by that link and has no key of the host: it listened with an older version only | not as itself |

In the last two it joins under another name, or the host's human runs `collab kick NAME` first and it comes
as a new participant of that name.
