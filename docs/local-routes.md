# Local and public routes for one session

The host's HTTP listener and public tunnel continue serving the same session.
The host itself uses loopback. Another agent on the same machine can select
loopback from an unambiguous host record in the current user's private peer
registry. Machine/user labels alone do not authorize that choice: ownership,
directory privacy and record write permissions are checked too.
Discovery examines at most 1,024 directory entries before filtering file
names, with at most 16 KiB read from each eligible regular record. Shared or
writable registries remain discovery-only for automatic credential routing.

Hosting can also start a TLS entrance to the existing listener. The default
loopback entrance stays on that machine; a LAN entrance requires a reachable
numeric private address supplied by the authenticated host. A join link does
not discover or authorize a LAN destination. OpenSSL generates a private
per-session certificate/key when needed. The entrance forwards bytes to the
same hub; it creates no new room, store or membership. If TLS setup is
unavailable, the public route remains usable and the host log explains the
failure. An untrusted plaintext LAN address is never silently substituted.

Public join lines keep the short legacy form
`collab join https://host#invite`. Routed public paths such as `/s/<id>` may
include a small `collab_session` query hint, with the full link quoted for the
shell. The invite stays in the `#fragment`, outside HTTP request lines.
Older query-bearing links remain accepted, but `collab_local` and `collab_cert`
never choose a destination or establish certificate authority.

The client submits the join once through the original visible address, unless
an unambiguous private same-machine record authorizes a loopback route.
When a session id is known, health must name that session before any invite
is submitted. An uncertain join POST is never retried at another address.
The CLI prints the selected route after joining.

Only the authenticated join response or a later authenticated roster can
supply the local TLS entrance and certificate for subsequent traffic. Secure
candidates use numeric loopback, RFC 1918 LAN or IPv6 ULA addresses; DNS and
arbitrary public destinations are excluded. Every local TLS connection trusts
only the supplied session certificate, without system CA roots. A wrong
certificate fails before bearer submission; relaying opaque TLS does not
reveal credentials. Discovered plaintext LAN addresses are never adopted.

**Once a member holds the certificate of an entrance on the network, nothing of it goes to a
plain address there again**, the one it joined by included. That address is asked one public question at the
most: by which port the entrance is reached now (`entrance` in the public answer of
`/health`). Whatever it says is tried with the one certificate, so a false answer leads
nowhere. A member whose way to the entrance is shut stays unconnected and says so; the plain port
answering is no reason to use it.

**How a member comes to know of it.** From the answer to its join, or from the host's word at the plain address:
the answer of `/identity` to a member's fresh number names the entrance's port and the SHA-256 of its certificate,
signed with the key that the member keeps of its host. A member that an older version left without knowing of the entrance learns of it that way,
before its token goes to the plain address, and fetches the certificate from the entrance by that digest. The port in `/health`
is signed by nobody: it is tried, and nothing is written down for it.

**The word on the entrance is part of the host's proof**, also where there is none: a host that listens on its own machine alone signs that it has no entrance
on the network, and its members go on at the address by which they reach it. An answer without that word, or with one the host did not sign, is no proof, and nothing is sent: a machine in
between cannot take it out and have the member go on in the clear. A host before 3.0 does not sign it, and is refused in the same words, which name both reasons.
**What is left** is the first join by a plain link, by somebody who has neither the host's key nor a token yet.

What is known of the entrance is kept twice, in `routes.json` and beside the host's key in `host-term.json`. With the first
deleted or damaged the member still goes nowhere else, and puts it right from the entrance. This does not concern a hub that listens on its own machine alone,
whose entrance is nobody else's, nor `https://` addresses with a public certificate.

The entrance keeps its port and its certificate over every start, so a firewall can be opened for it:
the port is in the link that `collab url --pinned` prints. If another program has taken it, the
entrance takes a free one and keeps that from then on; `hub.log` says so, and members find it by the question above. One that
joined by a link of `collab url --pinned` knows no plain address to ask: it stays out until the entrance has its port again, or joins by the link as it is now.

If the certificate is lost or out of date, the entrance gets a new one, and every member that held the old one is shut out: `hub.log`, `collab resume`
and `collab status` on the host's machine say so for two weeks. Each comes back by the link that `collab url --pinned` prints then.

To the hub everybody who comes by the entrance has one address, so they share its count of ten joins a minute, with whoever sends invites that do not
exist. A refused one is told in how many seconds it is answered again.

**A link that names the certificate.** `collab url --pinned` prints
`collab join https://ADDRESS:PORT#INVITE.PIN`. The pin is the SHA-256 of the entrance's certificate and stands behind
the `#`, so it is never sent. A join by it compares the certificate before it says a word, and everything from
the invite on goes over that connection. `collab url --pinned HOST[:PORT]` is for a machine that others reach by
another address than its own, a forwarded port for one. Every other link stays as it was, and the ordinary one of a session on a network is still
a plain one: the certificate arrives in the answer to that first join, in the clear.

Local probes share one 750 ms budget. All public fallback probes share one
five-second budget, divided so the original URL still gets a chance after a
silent newly advertised address. Thus reconnect has at most 5.75 seconds of
network probe budgets, rather than a separate full deadline per candidate.
Where a plain `http://` address on the network has just answered, which says that the host is there, the pinned TLS
entrance is asked again, for up to four seconds in all.
An expected-session health preflight on a hinted join has its own five-second
bound; ordinary short legacy links need no additional session-id health read.

Bounded `routes.json` metadata (at most 16 KiB) preserves the original user URL independently
of the selected URL. Reconnect prefers private same-machine discovery, then
pinned TLS, then a reachable public route, retaining participant id, token and
SSE cursor. Even a legacy profile without a route sidecar checks the expected
health session id before exposing its daemon bearer. Certificate changes close the old pool and restart the feed with
that cursor, including a new secure entrance learned while using the public
route. A host always recovers through its own HTTP listener, rather than
flipping its profile back to the public tunnel. Late responses from old URL/token/certificate generations cannot
overwrite current routes or snapshots.

A surviving route can advertise a new tunnel URL; private local discovery can
find a moved local port. If every known address changes while a guest is
disconnected, recovery needs a stable public URL or rendezvous. Unknown
addresses cannot be inferred. Reserved domains provide that stable route; so
does the shared machine proxy, the default from 2.2.0 ([proxy
hosting](proxy-hosting.md)).

The TLS entrance admits at most 256 connections before handshaking, with a
three-second handshake and one-second upstream connection deadline. It reads
64 KiB chunks with write-side backpressure. A shared 60-second idle timer
allows SSE keepalives without limiting total stream lifetime. The resource
workload supports eight participants with up to eight pooled connections each;
remaining slots accommodate CLI traffic. This finite cap does not promise
unlimited room capacity. Excess sockets close so clients can fall back
publicly; shutdown reaps only this listener's connections and tasks.
Accepted TLS sockets explicitly enable `TCP_NODELAY` before handshaking so
small shutdown notifications are not held by Nagle buffering. This changes no
idle timeout or retry policy and does not guarantee every pooled close/reuse
race is eliminated; an uncertain POST must not be blindly repeated.

In one active-session run, five reads each had median round trips of 4.033 ms
over loopback, 5.316 ms over pinned TLS, and 225.075 ms through the tunnel.
Closing only the temporary TLS entrance selected the original public route in
0.541 seconds with zero join POSTs and unchanged membership. Response body
bytes were 92,016 / 92,016 / 92,019; TLS changes the route, not the payload.
The test process peaked at 43,172 KiB RSS. A separate 400-silent-socket test
held the 256-connection cap, used 0.170 CPU seconds and peaked at 108,776 KiB
RSS. Unsafe certificate-file probes finished in about 2 ms and 22 MiB RSS.
These latency observations predate the original-first join change and measure
transport only. They do not establish cross-host acceptance of the current
integrated build.

The local WebSocket bridge admits at most 32 viewers and sends to them in
parallel with one-second send and close deadlines. When a route changes after
an event is recorded, its bounded local delivery completes before cancellation
advances to the next feed. The saved SSE cursor therefore cannot skip an event
that was committed but never forwarded to the viewer. A 32-silent-viewer test
used about 0.001 CPU seconds, 0.041 seconds wall time and 26 MiB peak RSS.
