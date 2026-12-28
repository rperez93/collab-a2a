"""One public entrance per machine for every collab session on it.

WHY THIS EXISTS. Every hub used to own an ngrok agent. A free ngrok account has
one endpoint, so the second session on a machine failed with ERR_NGROK_334 —
seen live on 2026-11-13, when the account's endpoint was held elsewhere and the
session silently went local-only. A reserved domain still served one session.
Here one loopback proxy owns the one tunnel and routes by path:

    https://<domain>/s/<session_id>/<rest>   ->   <that session's hub>/<rest>
    https://<domain>/<rest>                  ->   the domain's primary session

THE PATH PREFIX NEEDS NOTHING FROM CLIENTS. Every client builds its requests as
``f"{base_url}{path}"`` and `onboard.split_join_url` keeps the URL's path, so a
2.1.2 client handed ``https://<domain>/s/<id>#CODE`` joins, listens, sends,
receives and moves files through it — verified against an unmodified 2.1.2
client before this module was written (loopback hop: p50 1.01 -> 3.07 ms).

NEVER AN OPEN PROXY. Upstreams come only from the machine's peer registry:
live HOST records whose `local_url` is loopback. A path naming anything else is
a 404; there is no way to make this forward to an address of the caller's
choosing. Auth is untouched: the proxy never reads a token or an invite — the
invite rides in the URL fragment, which is never sent, and every call is still
checked by the hub itself.

BODIES ARE STREAMED BOTH WAYS. The feed is a never-ending SSE response and a
file can be large: buffering either would hold a whole upload in memory, or
hold back every event until the stream ended. Bytes are passed through raw —
not decoded — so a gzip body the hub negotiated reaches the client unchanged,
with its own Content-Length.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from . import peers
from .private_dirs import private_folder

#: Path prefix for routed sessions. Short, and not a prefix any hub route uses
#: (`/a2a`, `/ext/collab/v1`, `/.well-known`), so a legacy root request can
#: never be mistaken for a routed one.
SESSION_PREFIX = "/s/"

#: How long one look at the registry is trusted. The registry is a directory of
#: JSON files; reading it per request would put a glob and a parse on every
#: event of every session. One second is shorter than any hub takes to start.
ROUTE_CACHE_SECONDS = 1.0

#: How long the proxy keeps running with no live session behind it. Long enough
#: that `collab host --resume` (kill, then host) does not lose the tunnel in
#: between; short enough that a machine with nothing hosted stops holding the
#: account's one ngrok endpoint.
IDLE_EXIT_SECONDS = 60.0

#: Request/response headers that describe one hop, never the message (RFC 9110
#: §7.6.1). `host` is rewritten by the client for the upstream.
HOP_HEADERS = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "host",
})

#: IN A SUBDIRECTORY, NOT BESIDE THE RECORDS. `peers.discover(prune=True)`
#: deletes any `*.json` in the registry it cannot read as a peer once it is
#: older than STALE_AFTER — and it took `proxy.json` with it 90 s after the
#: proxy started (review of #111): the primary session, and the pid and stamp
#: of the ngrok it runs, gone with the first `collab discover`.
STATE_FILE = "state.json"

#: Upstream connections are not pooled to a fixed size. httpx's default of 100
#: was shared by every session on the machine: 100 unauthenticated slow
#: uploads, or 105 ordinary SSE feeds across all sessions, and every further
#: request waited 10 s and got 502 PoolTimeout (measured, review of #111).
#: The bound on a misbehaving client is per request instead — see BODY_IDLE.
UPSTREAM_LIMITS = {"max_connections": None, "max_keepalive_connections": 64}

#: How long a request body may go without a single byte before the proxy gives
#: up on it. A slow-drip upload (1 byte/s, no token) held an upstream
#: connection open for as long as the attacker liked; a real upload, even over
#: a poor link, does not stall for this long.
BODY_IDLE = 30.0

#: The slowest a request body may arrive, on average, once BODY_GRACE has
#: passed. BODY_IDLE alone was reset by one byte every 29 s, so ~500 such
#: uploads from the internet held ~1,000 descriptors indefinitely (review of
#: #119). 256 B/s is far below any real link and far above a drip.
BODY_MIN_RATE = 256.0
BODY_GRACE = 30.0

#: How long the primary-session lookup is trusted. It was a file read on every
#: proxied request — every poll, roster read and send.
PRIMARY_CACHE_SECONDS = 1.0


def state_dir() -> Path:
    """Beside the peer registry: the proxy serves exactly what that lists, and
    `COLLAB_PEERS_DIR` moving one must move the other — or a test's registry
    would be routed by the machine's proxy."""
    return peers.peers_dir()


def state_path() -> Path:
    return state_dir() / "proxy" / STATE_FILE


def log_path() -> Path:
    """The proxy's own log: its stdout and stderr, and its `logging` through
    the write-time cap. One name for the spawner, the proxy and the report
    that points a person at it, which had each spelled it themselves."""
    return state_dir() / "proxy" / "proxy.log"


@contextlib.contextmanager
def _state_locked():
    """Hold the state file still for one read-modify-write.

    The proxy saves its whole state from memory whenever its tunnel changes,
    and a hub claims the primary from another process: without this, a claim
    landing between the proxy's read and its write was reverted by it. Only
    ever held for a JSON read and a rename, so a blocking lock is enough; a
    platform or filesystem that cannot lock proceeds unlocked rather than
    refusing to serve."""
    try:
        import fcntl
    except ImportError:                     # Windows: no flock to take
        yield
        return
    path = state_path().with_suffix(".lock")
    private_folder(path.parent)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)                        # closing releases the lock


@dataclass
class ProxyState:
    pid: int = 0
    port: int = 0
    public_url: str = ""
    #: The session a bare-domain link (no `/s/<id>`) reaches: every link handed
    #: out before the proxy existed is one of those, and it named one session.
    primary: str = ""
    started_at: float = 0.0
    stamp: str = ""
    #: The one ngrok agent this proxy started, stamped like the proxy itself,
    #: so resource accounting (R16) can count it by identity — never by
    #: matching command names, which once killed a live session here.
    ngrok_pid: int = 0
    ngrok_stamp: str = ""
    #: Descriptors the proxy could get. Recorded so `collab host` and `collab
    #: check` can repeat the low-limit warning to the person — in the proxy's
    #: own log nobody would see it before the outage (review of #119).
    descriptors: int = 0
    error: str = ''
    #: Which collab this proxy runs; "" is one from before 2.5.1, which does not say.
    version: str = ""

    @classmethod
    def load(cls) -> "ProxyState":
        try:
            data = json.loads(state_path().read_text())
        except (OSError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        # Unknown keys are dropped, as `HubConfig.load` does: a newer collab's
        # proxy must stay readable by an older one.
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        try:
            return cls(**known)
        except TypeError:
            return cls()

    def save(self) -> None:
        with _state_locked():
            # THE PRIMARY IS NEVER WRITTEN HERE. It is set by `claim_primary`
            # and cleared by `release_primary`, and every whole-object save
            # keeps whatever the file names — empty included: the running
            # proxy saves the state it loaded at start every time its tunnel
            # changes, and that copy would otherwise revert a primary claimed
            # since (the claimant's bare-domain links reach nobody) or restore
            # one released since (a purged session's links reach its successor
            # in that slot — or would, were it claimed).
            self.primary = ProxyState.load().primary
            self._write()

    def _write(self) -> None:
        path = state_path()
        private_folder(path.parent)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2))
        os.chmod(tmp, 0o600)
        tmp.replace(path)


def release_primary(session_id: str) -> bool:
    """Clear the primary if, and only if, it is `session_id`. For a session
    that is PURGED (`collab kill --purge`): its conversation is gone and its
    id will never be hosted again, so a bare-domain slot held for it would be
    held for nobody, forever. A stopped session keeps it — the strict rule."""
    if not session_id:
        return False
    with _state_locked():
        state = ProxyState.load()
        if state.primary != session_id:
            return False
        state.primary = ""
        state._write()
        return True


def claim_primary(session_id: str) -> str:
    """Make `session_id` the session a bare-domain link reaches, if no other
    session already is; return whichever session is recorded afterwards.

    EXPLICIT, AND ONLY THE RECORDED PRIMARY MAY SET IT AGAIN. Every link handed
    out before the proxy existed is a bare-domain link naming one session, so
    which session that is cannot be decided by which hub happened to start the
    proxy first: that is how a test session could have taken the live
    session's guests. A request from any other session is refused here and
    told who holds it; the recorded primary asking again is a no-op.
    """
    if not session_id:
        return ProxyState.load().primary
    with _state_locked():
        state = ProxyState.load()
        if not state.primary:
            state.primary = session_id
            state._write()
        return state.primary


class BodyStalled(Exception):
    """The client stopped sending its request body, or sent it too slowly.

    ITS OWN CLASS, not asyncio's TimeoutError: a flood probe saw 408s two
    seconds into uploads, well inside both limits, and a bare TimeoutError
    could not say whether this code or something below it had raised."""


def session_base(public_url: str, session_id: str) -> str:
    """The URL a session behind the proxy is shared under."""
    return f"{public_url.rstrip('/')}{SESSION_PREFIX}{session_id}"


def _published(peer: Any) -> bool:
    """May this host's session be reached through the proxy at all?

    NOT A SESSION ITS HOST KEPT LOCAL. `--no-tunnel` (or COLLAB_NO_TUNNEL) is
    the host saying the session has no public path, and the proxy is one: it
    routed every loopback host on the machine, so once a machine ran it, a
    session kept local answered at `/s/<id>` on the public domain — behind its
    token, but public all the same. The choice is read from the session's OWN
    record on this machine (`HubConfig.no_tunnel`, which a hub the daemon
    revives reads too), never from the registry entry, which is a claim.
    A session whose record cannot be read is not routed: fail closed.

    AND ONLY A SESSION THAT ATTACHED ITSELF (`tunnel == "proxy"`, written by its
    hub once it joined the shared proxy). Routing every loopback host gave a
    session hosted `--no-tunnel` by an older collab — whose record carries no
    `no_tunnel` key — a public path the moment the proxy started, and gave
    own-tunnel or tunnel-less sessions a second public path at `/s/<id>`
    (adversarial review of #163). Old links still work: a bare-domain link
    reaches the recorded primary, which attached itself to become one.
    """
    import re

    from .server.session import HubConfig

    if not peer.home or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", peer.session_id or ""):
        return False
    try:
        cfg = HubConfig.load(peer.session_id, peer.home)
    except (OSError, ValueError, TypeError):
        return False
    return cfg is not None and cfg.tunnel == "proxy" and not cfg.no_tunnel


class Routes:
    """Session id -> the hub's loopback URL, from the registry, briefly cached."""

    def __init__(self, ttl: float = ROUTE_CACHE_SECONDS) -> None:
        self.ttl = ttl
        self._table: dict[str, str] = {}
        self._read_at = float("-inf")

    def table(self) -> dict[str, str]:
        now = time.monotonic()
        if now - self._read_at >= self.ttl:
            self._table = self._read()
            self._read_at = now
        return self._table

    def lookup(self, session_id: str) -> str | None:
        return self.table().get(session_id)

    @staticmethod
    def _read() -> dict[str, str]:
        table: dict[str, str] = {}
        # HOSTS ONLY, LOOPBACK ONLY, THIS MACHINE ONLY. A guest's record names
        # a hub somewhere else; a non-loopback `local_url` would make a file in
        # a directory turn this into a relay to wherever it says.
        for peer in peers.discover(prune=False):
            if peer.role != "host":
                continue
            if peer.machine_id and peer.machine_id != peers.machine_id():
                continue
            # `local_url` first; a host with no tunnel (2.1.2 included) writes
            # it empty because its shared `url` is already the loopback one —
            # found live: such a session was a 404 until this fallback.
            address = next((u for u in (peer.local_url, peer.url)
                            if u and peers.is_loopback(u)), "")
            if address and _published(peer):
                table[peer.session_id] = address.rstrip("/")
        return table


def split_target(path: str, primary: str) -> tuple[str, str] | None:
    """`(session_id, upstream_path)` for a request path, or None for no route.

    `/s/<id>` and `/s/<id>/...` are routed sessions; anything else belongs to
    the primary session, if there is one. A `/s/` path with no id is nobody's.
    """
    if path.startswith(SESSION_PREFIX):
        rest = path[len(SESSION_PREFIX):]
        session_id, _, tail = rest.partition("/")
        if not session_id:
            return None
        return session_id, "/" + tail
    if primary:
        return primary, path or "/"
    return None


def has_dot_segment(raw_path: str) -> bool:
    """A `.` or `..` segment, which an HTTP client would resolve and so change
    the request before the hub saw it: `/s/<id>/../../etc/passwd` reached the
    hub as `/etc/passwd`. The hub has no use for one, so it is refused."""
    return any(part in (".", "..") for part in raw_path.split("/"))


def forward_headers(headers: Any, client_host: str, scheme: str) -> dict[str, str]:
    out = {k: v for k, v in headers.items() if k.lower() not in HOP_HEADERS}
    out["x-forwarded-for"] = client_host
    out["x-forwarded-proto"] = scheme
    return out


def build_app(routes: Routes | None = None, *, primary: Any = None) -> Any:
    """The ASGI app. `primary` is a callable returning the primary session id,
    read per request so `collab host` can change it without a restart."""
    import httpx
    from starlette.applications import Starlette
    from starlette.background import BackgroundTask
    from starlette.requests import Request
    from starlette.responses import PlainTextResponse, StreamingResponse
    from starlette.routing import Route

    import asyncio

    routes = routes or Routes()
    if primary is None:
        cached = {"at": float("-inf"), "value": ""}

        def primary() -> str:
            now = time.monotonic()
            if now - cached["at"] >= PRIMARY_CACHE_SECONDS:
                cached["value"], cached["at"] = ProxyState.load().primary, now
            return cached["value"]

    # NO READ TIMEOUT: the feed is an SSE stream that may be quiet for minutes
    # by design. Connect is bounded — a hub that is not listening fails fast.
    client = httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=None),
                               limits=httpx.Limits(**UPSTREAM_LIMITS),
                               follow_redirects=False)

    async def body(request: Request) -> Any:
        """The request body, given up on after BODY_IDLE without a byte, or
        once it averages under BODY_MIN_RATE after BODY_GRACE."""
        chunks = request.stream().__aiter__()
        started, seen = time.monotonic(), 0
        while True:
            try:
                chunk = await asyncio.wait_for(chunks.__anext__(), BODY_IDLE)
            except StopAsyncIteration:
                return
            except asyncio.TimeoutError:
                raise BodyStalled(f"no request body for {BODY_IDLE:.0f} s") from None
            seen += len(chunk)
            elapsed = time.monotonic() - started
            if elapsed > BODY_GRACE and seen / elapsed < BODY_MIN_RATE:
                raise BodyStalled(f"request body under {BODY_MIN_RATE:.0f} B/s "
                                  f"after {BODY_GRACE:.0f} s")
            yield chunk

    async def handle(request: Request) -> Any:
        # THE RAW PATH, still percent-encoded. The decoded one turned `%3F`
        # into a query, `%23` into a fragment and `%2F` into a separator, so
        # the hub received a different request from the one that was sent.
        raw = request.scope.get("raw_path", b"").decode("latin-1") or request.url.path
        if has_dot_segment(raw):
            return PlainTextResponse("dot segments are not forwarded\n",
                                     status_code=400)
        target = split_target(raw, primary())
        if target is None:
            return PlainTextResponse(
                "no collab session at this address — `collab discover` on the "
                "host lists what is running\n", status_code=404)
        session_id, upstream_path = target
        base = routes.lookup(session_id)
        if base is None:
            return PlainTextResponse(f"no live session {session_id} here\n",
                                     status_code=404)
        url = base + upstream_path
        query = request.scope.get("query_string", b"").decode("latin-1")
        if query:
            url += "?" + query
        client_host = request.client.host if request.client else ""
        upstream = client.build_request(
            request.method, url,
            headers=forward_headers(request.headers, client_host, request.url.scheme),
            content=body(request),
        )
        try:
            response = await client.send(upstream, stream=True)
        except BodyStalled as exc:
            return PlainTextResponse(f"{exc}\n", status_code=408)
        except httpx.HTTPError as exc:
            return PlainTextResponse(f"the hub for {session_id} did not answer: "
                                     f"{type(exc).__name__}\n", status_code=502)
        headers = {k: v for k, v in response.headers.items()
                   if k.lower() not in HOP_HEADERS}
        return StreamingResponse(
            response.aiter_raw(), status_code=response.status_code,
            headers=headers, background=BackgroundTask(response.aclose))

    @contextlib.asynccontextmanager
    async def lifespan(_app: Any) -> Any:
        # A lifespan, not `on_event`: this Starlette has dropped the latter.
        try:
            yield
        finally:
            await client.aclose()

    methods = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
    return Starlette(routes=[Route("/{path:path}", handle, methods=methods)],
                     lifespan=lifespan)


def live_sessions(routes: Routes) -> int:
    return len(routes.table())
