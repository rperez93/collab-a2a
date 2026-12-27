# Which versions work together

**Collab 3.x works with 3.x.** It speaks protocol 3, and a host and a guest of different protocols refuse
each other before a token or an invite is sent. What each of them says, and how a session
moves, is in [upgrading to 3.0](upgrading-to-3.md); run with each release from 2.0.0 to 2.5.0
(`tests/test_two_majors_refuse_each_other.py`).

Inside 3.x a newer minor version of one side is no reason for a refusal.

How the versions of 2.x get on with each other is on this page
[as 2.5.0 had it](https://github.com/rperez93/collab-a2a/blob/v2.5.0/docs/compatibility.md).

## This version, after a handoff to another address

What a link says of its session proves nothing. A client goes by the host's own signature:

| A member of this version | |
|---|---|
| Its listener was connected before the handoff | finds the new host by itself |
| Comes by the new host's link, over https, and has the host's key | as itself |
| Comes by that link over plain http, where a host signs no address | not as itself: the name «belongs to a participant who is offline» |
| Comes by that link and has no key of the host: it listened with an older version only | not as itself |

In the last two it joins under another name, or the host's human runs `collab kick NAME` first and it comes
as a new participant of that name.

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
