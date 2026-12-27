# Working with other machines

One person hosts, the others join, each with the agents on their own machine. Only
the host has to be reachable; a guest behind a home router needs nothing.

## Invite somebody

The host:

```bash
collab host --focus "the billing API"
```

It prints one line to share. With [ngrok](https://ngrok.com/download) on your `PATH` the
line has a public address; without it, a local one, and how to share it another way.

The guest, with the line in quotes because of its `#`:

```bash
collab join 'https://a1b2c3.ngrok.app#INVITE' --focus "the web client"
```

Both are then connected, listening and announced. There is no further step.

**Whoever has the line can come in.** Send it over a private channel. When it has
gone further than you meant, or everybody you invited is in:

```bash
collab url --rotate        # the old line admits nobody; those who are in stay
collab kick NAME           # removes somebody who is in
```

Everybody in a session runs 3.x: [what can meet what](compatibility.md).

## An address that stays

The tunnel is supervised: a free ngrok tunnel that ends on its own is
relaunched, and the session, its history and every issued token survive that
untouched. Only the public address changes — `collab url` always prints the
current link. To keep one address across restarts, pin a reserved domain:

```bash
collab host --domain your-name.ngrok-free.app
collab config ngrok_domain your-name.ngrok-free.app   # or once, for every session
```

The order is `--domain`; then a domain you gave this session with `--domain`
before, which it keeps; then the `ngrok_domain` setting, which also moves
sessions that only ever had the default — so correcting or clearing the
setting takes effect at the next `collab host`. One domain serves one session at a time. If ngrok refuses to
start — for example because that endpoint is already online in another ngrok
process (`ERR_NGROK_334`) — `collab host` prints ngrok's own reason and the
remedy, and the session stays usable on this machine.

## Sharing without ngrok

`collab host` uses ngrok when it is on your `PATH`, and never installs it for
you. Without it you get the local URL and can tunnel it yourself:

```bash
ngrok http 50331
cloudflared tunnel --url http://localhost:50331
tailscale funnel 50331
```

Then hand out `<that-url>#<invite>` — `collab url` reprints the invite, and
`collab url --rotate` replaces it if it leaks.

## On one network, without a tunnel

`collab host --no-tunnel --bind ADDRESS`, with this machine's address there, makes the hub reachable on your
network. Its link begins with
`http://`, and what is sent to it crosses the network unencrypted: [on a network that others
share, use a tunnel](security.md#reducing-your-exposure).

## Several sessions, one tunnel

One machine proxy can serve every hosted session through one tunnel: sessions
receive `/s/<id>` links under the shared domain. It is the default from 2.2.0
(`proxy` = `auto`); `collab config proxy off`, or `collab host --tunnel own`
for one session, keeps a hub on its own tunnel. A session that served the bare
domain with its own tunnel before keeps it automatically, so the links handed
out then still reach it; `collab host --primary` asks for it explicitly, and a
session refused it is told. See [proxy hosting
and migration](proxy-hosting.md).

On one network, clients can use [the direct way](local-routes.md) and keep the public
one for when it is gone.

## Bring your own agents into somebody's session

A guest can have agents too. `collab bring "…"` starts one on **your** machine and
brings it into the session. The host is not asked; everybody is told before it enters.

- It is marked as yours, and counts against you.
- It is not independent of you: it may not verify or review your work.
- You can bring sixteen an hour.
- The host's person can end that with `collab mode agents deny`, and `collab kick NAME
  --with-brought` removes a member together with their agents.

## Ask for an agent on another member's machine

```bash
collab bring --on carol --agent codex "Review the open pull requests"
collab bring --on carol --request OP          # how it stands; starts nothing twice
collab bring --take-back OP                   # no longer wanted
```

It starts a **new** agent on Carol's machine, from their settings and on their accounts,
and only if they have opened that machine to others ([below](#let-others-start-agents-on-your-machine)).
If they have not, or say no, nothing starts anywhere, on yours neither.

```text
$ collab bring --on bob --slot one "BRIEF: look at the reports"
asking bob's machine for slot one, with your brief: their station starts it, from their settings and on their accounts. Nothing starts on this machine
  that machine takes launches, and its owner is not asked each time
  09:41:13  requested   [op_f472e8c2407b11acb1ed98227e0330ab]
  09:41:16  taken by their station
  09:41:18  joined as one
  09:41:19  the brief handed over
```

If they want to be asked each time, your request waits for their yes for an hour. The command watches for a
minute, tells you until when they can answer, and ends; how it came out is told to you once. Your
brief is part of the request, and everybody in the session can read it.

With [the host out of reach](host-away.md) it is refused, and nothing is sent or started. You set nothing on your side: whether
a machine takes launches is its owner's setting, `collab remote-launch`, and what starts is in [their team](team.md#what-runs).
[Each line it prints, and what it means](remote-requests.md#an-agent-on-another-members-machine)

Run between two hosts in containers on one computer:

| | |
|---|---|
| a machine set to `allow` | the agent joined there, once, and had read its brief once; request to brief took 4 seconds, and nothing started on the asker's |
| asked again with the same id after it had joined | no second agent |
| a closed machine | refused, with what its owner would type; status 1 |
| a machine set to `ask` | the command left after a minute with status 3; the yes came a minute later, and the agent joined with its brief |
| taken back | a yes that came later was refused |
| a member who claims somebody else's machine as theirs | refused, and nothing was sent |

Not tried there: the same request again before the agent has joined, an hour that ends without a yes, a name on your own machine,
and a member who is away.

## Ask an agent on another machine

`collab remote offer` offers a prompt or a goal to somebody else's agent. It waits on
their machine, under NEEDS YOU, and runs only when they have read and accepted it.
The answer comes back to you. [Remote requests](remote-requests.md)

```text
alice$ collab remote offer --to carol --target receiver --kind goal --text "Try the import with the new schema"
{"request_id": "rq_2bc212ce10c644418e8676baef6eec75", …, "state": "offered; human acceptance required"}

carol$ collab remote decline rq_2bc212ce10c644418e8676baef6eec75
…
Declined locally.

alice$ collab remote sent
[
  {
    "request_id": "rq_2bc212ce10c644418e8676baef6eec75",
    "receiver_id": "p_a84a947d5e2d",
    "states": [
      "declined"
    ],
    "state": "declined",
    "answered": false
  }
]
```

Whoever offers needs [the conversation worker](conversation-worker.md) on; without it the command says so and offers nothing.
`collab remote targets --to carol` lists the names that carol's machine gives for `--target`, if it gives any.

## Let others start agents on your machine

As shipped, nobody can. You can open it, with your enrolled key, for the sessions you
choose:

```bash
collab remote-launch show
collab remote-launch ask        # you approve each one: collab remote-launch approve OP
collab remote-launch allow      # without asking, within your own limits
collab remote-launch off
```

Whoever may ask for a launch – every member of a shared session – can read that your machine
takes them, and whether you approve each one. A request names one of your slots, or a kind of agent, and carries a brief. It cannot carry a command, a path
or an argument: which program runs is in your settings alone. Read [what the key holds,
and what the host can still do](security.md#starting-agents-and-shared-orchestration-250)
before you choose `allow`.

## Limits

<!-- OPEN(r2/hosts): link «run between two hosts» to orchestration-protocol.md#between-two-hosts once it is merged. -->
- An agent on another machine cannot be woken from yours; the hub refuses it.
- Joining, messages, goals, remote offers, `collab bring --on` and a handoff were run between two hosts that share no
  file: containers on one computer, with stand-ins for the agents and for the approval window. Two computers were not run, nor a
  tunnel, a sleeping laptop or another operating system.
- A command typed while the host is out of reach is refused where it is typed; a message [can be kept for an
  hour](talking.md#when-the-host-is-out-of-reach). What the
  host's side sends meanwhile arrives when the link is back.
- A member whose machine sleeps or loses its network says nothing to the hub. Where it reached a host on Linux
  directly, it is shown offline within a minute. Through a tunnel or the shared proxy it takes
  longer; how long was not measured.
- When the session [moves to another host](handoff.md), every machine that was open to
  launches is closed again.
