# One tunnel for multiple sessions

`collab host` can attach a session to a shared machine proxy, one tunnel for
every session on the machine. The public link is
`https://domain/s/<session_id>#<invite>`. The proxy preserves authentication,
streams events and file bodies, and routes only to local live host records.

It is the default from 2.2.0 (`proxy` defaults to `auto`): after upgrading,
`collab host` attaches to the machine's proxy and a session's address becomes
`/s/<session_id>`, except for a session that served the bare domain with its own tunnel
before, which keeps it, so links handed out then (the root, with the invite
in the fragment) still reach it. A session born on the proxy never takes the
root automatically. `collab config proxy off` or `collab host --tunnel
own` keeps a hub on its own tunnel.

```bash
collab config proxy on                 # every session on this machine
collab host --tunnel proxy             # this session only
collab host --tunnel own               # this session on its own tunnel
collab host --no-tunnel                # local only
```

`on` and `auto` use the shared proxy; `off` uses a separate tunnel per hub.
`proxy` is a machine setting: one proxy serves the whole machine, so an
agent's own settings layer cannot choose it.

## The primary session

A bare-domain link (no `/s/<id>`) reaches one session, the **primary**: every
link handed out before the proxy existed is such a link, and it named the
session that held the domain then. That session claims the primary itself on
its first attach — it published the root before, so its old links must keep
reaching it — and any session can ask explicitly with `collab host --primary`
(which implies `--tunnel proxy`). The choice is kept with the session, so a hub
its daemon revives asks again. Starting or restarting the proxy never chooses
one, and a session born on the proxy never claims it by itself. Once recorded, only that session may set it; a second
session asking is refused, `collab host` says which session holds it, and the
refused claim is not kept (ask again with `--primary` once the slot is free). The
primary remains fixed when that session stops: the bare route returns 404,
never another session, until it is hosted again. `collab kill --purge` of the
primary session releases it, since a purged session never comes back.
Otherwise, changing it is deliberate: with the proxy stopped, remove `primary`
from `proxy/state.json` in the peer registry.

Only a session whose hub attached itself to the proxy (`--tunnel proxy`) is
routed at `/s/<id>`; one with its own ngrok, a failed tunnel, or a record from an
older collab is not. Guests of a session that is NOT the primary must rejoin
with its `/s/<id>` link once it moves behind the proxy: their old bare-domain
link reaches the primary's hub, which refuses their token (the daemon then
says it was removed — it was not; it needs the new link).

A session its host kept local (`--no-tunnel`, or `COLLAB_NO_TUNNEL=1`) is
never routed: the proxy reads each session's own record on this machine and
skips it, so it is a 404 at `/s/<id>` and on the bare domain, and stays one
when its daemon revives its hub. A session whose record the proxy cannot read
is not routed either.

An explicit host mode is saved for resume. Local-only hosting starts neither
kind of tunnel. A requested domain differing from a running proxy produces a
visible error; choose a separate tunnel if that different domain is intended.

The hub never owns the shared proxy PID or its tunnel PID. Stopping a hub
withdraws only its route; other sessions keep serving. The proxy exits after
60 seconds without live host records. If it dies, a hub watcher restarts it
on its next tunnel check. Local clients remain able to use their direct hub URL.

## Moving a session onto the proxy

A session on its own tunnel holds its reserved domain, which on a free ngrok
account is the one endpoint. Moving it is one command:

```bash
collab host --resume <session_id> --tunnel proxy --primary --keep
```

It does the cutover in order. It records the new mode with the session, so a
hub revived meanwhile comes up attached. It stops the session's listener first
and waits for it, since the listener is what revives a dead hub. It then stops
the session's running hub, whatever its tunnel, and its own ngrok, by their
recorded stamps, and waits — up to 20 s each — until they have exited. Only if
the session's record still names the hub it stopped does it start the new hub,
whose proxy takes the same domain. If anything has not exited, or a hub was
started for the session meanwhile, it stops and says so rather than starting a
proxy ngrok would refuse (ERR_NGROK_334) or a second hub. Like any `host --resume`
it mints a new invite; guests already in the session keep their tokens, and the
bare-domain address they hold reaches the primary. The proxy never seizes or
kills a tunnel some other session holds: a domain in use there produces the
provider error and leaves the hub available locally.
A reserved domain preserves remote URLs across restarts; an unreserved address
may change and must be re-shared. Use `collab url` to inspect the current link.

Proxy state and process logs live in `proxy/` under the machine peer registry;
the tunnel log is `proxy-ngrok.log` in the registry root. `proxy/proxy.log` is
capped like `hub.log`, at 10 MB with its rotation, while the proxy runs. Startup
errors are also stored in the host session for its normal tunnel diagnostic.
The proxy owns its tunnel supervision; a hub merely observes the shared address.

## What a second copy of a session would cost

Nothing here is built: a session lives on one host, and a host that is lost
takes the session with it until it returns. Before any design for a standby
is chosen, the cost of keeping one was measured on the hub's real write – one
commit to its database – with a copy in a separate process and a delay added
to the link (`benchmarks/replica_latency.py`; one writer, a constant delay, no
batching, so these are the figures of a single waiting write).

| What the write waits for | 0 ms link | 20 ms | 80 ms | 200 ms |
|---|---|---|---|---|
| nothing – no copy | 2.2 ms | – | – | – |
| nothing – a copy is sent to, not waited for | 2.9 ms | 2.6 ms | 2.8 ms | 4.7 ms |
| the one copy has committed | 5.9 ms | 26.8 ms | 97.5 ms | 217 ms |
| the first of two copies (a majority of three) | 5.1 ms | 26.1 ms | 96.4 ms | 216 ms |
| the same, the other copy ten times further | 5.0 ms | 26.3 ms | 96.1 ms | 220 ms |
| both copies | 6.2 ms | 26.2 ms | 100 ms | 220 ms |

Median of 200 writes per cell up to 20 ms, 50 at 80 ms and 20 at 200 ms; the
95th percentile is within 15 % of the median in every waiting cell but one
(143 ms for one copy at 80 ms). Measured on one Linux machine while three
other test runs were using it (load average 30), so the commit itself is
slower here than on an idle disk; the hub's own CPU stays under 1.2 ms a write
in every mode.

Three things follow, and the design must be read against them:

- **A write that waits for a copy costs one round trip plus the copy's own
  commit** – 4 to 17 ms above the link's delay. Over a tunnel of 80 ms that is
  about ten writes a second from one writer, against 447 with no copy.
- **A copy that is not waited for costs under a millisecond, and protects only
  what has arrived.** At the instant the last write returned, 12 to 28 rows had
  not been acknowledged. That count is a reading taken at one moment; it is not
  a bound on what a failure would lose.
- **Waiting for a majority hides a slow copy from the writer and not from the
  record.** With one copy ten times further away the write took no longer, and
  that copy was 8 or 9 rows behind when the run ended – up to 1.8 s to catch up
  at 200 ms.

The other half of the same question – what it costs the host to ask its own
public address which session answers – is 5 to 19 ms when the address is
healthy, the five-second deadline when it is silent, and about 0.4 s of CPU an
hour at the default interval.
