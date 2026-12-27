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
