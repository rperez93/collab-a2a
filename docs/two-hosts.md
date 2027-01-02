# Run collab between hosts that share no file

What collab does between two machines cannot be seen on one: there every «other machine» is a second folder. `benchmarks/hosts`
starts a few containers, each with an install of collab, files, a user, a name and an address of its own, and lets them work
together over a network that can be cut. It is for whoever changes collab, and for [the picture of a handoff](screenshots.md).

```bash
python3 benchmarks/hosts/stories.py first /tmp/two-hosts      # one story; its record goes into that folder
python3 benchmarks/hosts/stories.py handoff /tmp/a-handoff    # a session moves from one host to another
python3 benchmarks/hosts/stories.py clean                     # removes the images that the stories built
```

`--help` lists the stories. One takes a few minutes; `first --wait-for-keys` waits out the ten minutes of a new approval key too. The
folder then holds `record.txt`, which says in order what was done and what each side answered, and each host's own state and logs.

**It needs** Docker, or another client that is named in `COLLAB_HOSTS_DOCKER`, and Python 3.11 or later. The first run builds an image, and
for that alone it fetches a Debian and a Python image and collab's dependencies.

**It starts nothing but containers**, on a network that it makes for the run and that has no way out. No port of yours is opened, none of
your folders is mounted, and no tunnel, no agent's program and no model is started: the agents are stand-ins, and so are the approval window
and its key. What it made is removed at the end, also when the run is killed; the images stay until `clean`.

**What it does not show.** The containers are one computer: one kernel and one clock of the processor. Two real computers, a public tunnel
and a real approval window are not in it, and every record says so in its first line.

The suite does not run it, and the package does not contain it.

## What was seen between two hosts

What the pages say of «another machine» was run so, with the stories of this harness, on 2.5.0 and on what became 2.5.1 and 3.0. Where a run
found a fault, the row says what was seen after its mend.

**This is not two computers.** The hosts had one kernel, one boot id and one processor clock. The agents were stand-ins, and so were
the approval window and its key: nothing here shows that a window opened or that a person approved. **Not shown:** two computers, a
WAN, a NAT, a sleeping laptop, another operating system, a native approval window. The shared proxy was run once, and a public tunnel once, for
eight minutes, each to see one thing: how long a member whose link is cut in silence is still shown online.

| Between the two | What was seen |
|---|---|
| A message each way | Read once by each agent |
| A goal for an agent on the other host | Typed there, once |
| An agent asked for on one host | Started once by the other's station, and nothing on the asker's. The request was sent by a program |
| The link cut for a minute, with no word to either side | What the session's host sent arrived once afterwards, a goal too. What the cut member typed was refused where it was typed, and was not sent later |
| A member whose link is cut and stays so | Offline in the roster 49 s later on a direct connection; behind a public tunnel, with 2.5.1, still online after eight minutes (3.0 shows it as [«not heard from»](concepts.md#online-not-heard-from-offline)), and what was sent to it arrived once it was back. A launch asked for before that ended `unavailable`, and one after it was refused at once |
| A planned handoff while a third member talks | Of 54 messages 47 were taken: none was lost, none came twice. The other 7 were refused where they were typed |
| A host put back from a backup, which cannot reach its successor | It took writes. 3.4 s after it could reach it, it let go and listed the 4 that it alone may hold. The connected member was told of its request by id, and of a message and a task by their number |

### A remote request, finding by finding

The ten findings A1 to A10 are from an audit of 2.4.0 by reading. This is what happened when each was tried between two hosts.

| | The finding | Between two hosts |
|---|---|---|
| A1 | A lost answer to `approve` blocks every retry | Accepted again with a new approval, and delivered once |
| A2 | The host cannot read what became of its connection goal | `collab remote result` says it |
| A3 | The pages were stale | Read, not run |
| A4 | A request arrives in silence | The agent was told after 18 s, by the request's id and none of its words |
| A5 | A decline or an expiry is not told | `declined` reached the sender in 2 to 4 s; `expired` was shown on both sides after the fifteen minutes |
| A6 | The sender cannot learn the target | A wrong one was refused, and the receiver told which to give. `collab remote targets` gave it where launches are allowed |
| A7 | A new key is ready too late for the request | **Still so, on purpose.** The refusal says that the request expires first; a fresh one was delivered once the key was ready |
| A8 | A wrong clock is met with a line in a log | **In part.** A receiver 45 s or 20 min behind is told by how much. One 20 min ahead lost the request; since 3.0 the hub's time decides whether a request is over, and it arrives. [What a clock may be off for an approval](remote-requests.md) |
| A9 | `accept` waits without a word | It says that the window is open while it waits |
| A10 | Two real listeners were never run | The answer came back, and the sender's agent was woken for it |

**A link that goes after the person's yes.** Before the hub has the approval, or where only its answer is lost: accept again; it was
delivered once. While the approval is being spent: it is never delivered, `accept` says so and opens no window, and `collab remote
decline` tells the sender. After it was spent: delivered once, and the sender hears so when the link is back. In none of the five
cases did a prompt arrive twice.
