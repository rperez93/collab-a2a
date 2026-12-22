# Older clients at a newer hub

Which released clients can work with a newer host, and what a handoff is to
them. Each row is held by `tests/test_older_clients_meet_this_hub.py`, which
exports 2.1.2, 2.2.0, 2.3.0, 2.3.3 and 2.4.0 from their tags and runs their own
client, daemon and commands against this hub, on one machine over loopback.
Versions before 2.0.0 are refused by both sides ([v2](v2.md)).

| | 2.1.2 | 2.2.0 – 2.4.0 |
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
| Coming by that link | under another name: this version cannot prove who it was, so its tasks and direct messages stay with the old name | as itself |

`collab handoff` names, before its approval window, the members who will need a
fresh link; every older client is among them. The new host's `collab url` names
the session in its link after a handoff, which is how 2.2.0 and later recognise
their own session at an address they have never seen.

Not tested: these versions through a real tunnel, on Windows or macOS, and as
hosts for a newer guest.
