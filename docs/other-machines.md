# Working with other machines

## Quick start

**Host:**
```bash
collab host --focus "refactoring auth"
```
Prints one line to share. If `ngrok` is installed it is used automatically;
otherwise you get the local URL plus instructions.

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

The link is the only credential for joining, so anyone holding it can get in. If
it leaks, or you shared it more widely than you meant to, replace it:

```bash
collab url --rotate
```

That retires every invite issued so far and prints a new join line. It reaches
the hub that is already running — nothing restarts, and everyone already in the
session stays connected, because they hold their own token rather than the
link.

**Guest:**
```bash
collab join 'https://a1b2c3.ngrok.app#INVITE' --focus "the client side"
```

Both commands leave you **connected, listening, and announced** — there is no
separate "now start listening" step.

**Then:**
```bash
collab send "can you take the client side?"
collab task propose "migrate sessions to the new store"
collab task claim --id T_9d63a22b
collab file send ./build.tar.gz --to bob
collab who
```

A message is up to 8 000 characters; longer is refused with the reason, never
cut — an artifact goes as a file, and anything longer than a file's worth of
words is two messages.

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

## Shared public tunnel

One machine proxy can serve every hosted session through one tunnel: sessions
receive `/s/<id>` links under the shared domain. It is the default from 2.2.0
(`proxy` = `auto`); `collab config proxy off`, or `collab host --tunnel own`
for one session, keeps a hub on its own tunnel. A session that served the bare
domain with its own tunnel before keeps it automatically, so the links handed
out then still reach it; `collab host --primary` asks for it explicitly, and a
session refused it is told. See [proxy hosting
and migration](proxy-hosting.md).
