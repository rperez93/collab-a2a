"""A local address on another machine must never inherit the user's secrets."""
import asyncio
import base64
import json
import os
from pathlib import Path
import ssl
from urllib.parse import urlencode

import httpx
import pytest

from collab import routes
from collab.client import onboard
from collab.client.daemon import Daemon
from collab.client.hub_client import HubError
from collab.server.local_tls import LocalTLS, read_certificate, server_context


@pytest.fixture
async def secure(live_server, tmp_path):
    context = await asyncio.to_thread(server_context, tmp_path / "cert", "127.0.0.1")
    if context is None:
        pytest.skip("openssl certificate generation unavailable")
    forwarder = LocalTLS(live_server["base"], "127.0.0.1", context)
    await forwarder.start()
    pem = read_certificate(tmp_path / "cert")
    entrance = f"https://127.0.0.1:{forwarder.port}"
    # Only the authenticated original join response advertises the TLS
    # entrance. This fixture uses the real app/join handler and real TLS
    # channel; query data never supplies metadata to that response.
    route = next(route for route in live_server["app"].routes
                 if getattr(route, "path", "") == "/ext/collab/v1/join")
    original_join = route.dependant.call
    async def joined(request):
        result = await original_join(request)
        result["routes"] = {"session_id": "s_test", "public_url": live_server["base"],
                            "secure_local_url": entrance, "local_certificate": pem}
        return result
    route.dependant.call = joined
    try:
        yield {**live_server, "url": entrance, "pem": pem, "forwarder": forwarder}
    finally:
        route.dependant.call = original_join
        await forwarder.close()


def link(base, secure, sid="s_test", invite="invite"):
    return base + "?" + urlencode({"collab_session": sid, "collab_local": secure["url"],
        "collab_cert": base64.urlsafe_b64encode(secure["pem"].encode()).decode()}) + "#" + invite


async def test_original_join_authorizes_pinned_local_traffic_afterward(secure, tmp_path, monkeypatch):
    """The invite goes to the visible original; its response authorizes later local TLS."""
    from collab.cli import _client
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "guest"))
    original = secure["base"]
    raw = link(original, secure, invite=secure["invite"])
    profile, snapshot, _ = await asyncio.to_thread(onboard.join_session, raw, name="bob", start_daemon=False)
    assert profile.url == secure["url"]
    assert profile.session_id == snapshot["session_id"] == "s_test"
    saved = routes.load(profile)
    assert saved["original_user_url"] == original
    def read():
        with _client(profile) as client:
            return client.participants()
    assert (await asyncio.to_thread(read))["you"] == "bob"


async def test_a_wrong_query_certificate_cannot_override_the_authenticated_join_metadata(secure, tmp_path, monkeypatch):
    """Query hints have no pin authority, even when they name a real TLS entrance."""
    await asyncio.to_thread(server_context, tmp_path / "other", "127.0.0.1")
    wrong = {**secure, "pem": read_certificate(tmp_path / "other")}
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "guest"))
    raw = link(secure["base"], wrong, invite=secure["invite"])
    profile, _, _ = await asyncio.to_thread(onboard.join_session, raw, name="bob", start_daemon=False)
    assert profile.url == secure["url"]
    assert routes.load(profile)["local_certificate"] == secure["pem"]
    assert len(secure["store"].participants()) == 2


def test_hint_queries_preserve_only_expected_session_and_legacy_fragment(secure):
    """A query-supplied certificate must not authorize its query-supplied destination."""
    raw = link("https://public.invalid", secure)
    assert onboard.split_join_url(raw) == ("https://public.invalid", "invite")
    parsed = routes.hints(raw)
    assert parsed == {"session_id": "s_test"}
    context = routes.tls_context(secure["pem"])
    assert context.check_hostname is False
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert len(context.get_ca_certs(binary_form=True)) <= 1
    with pytest.raises((ValueError, ssl.SSLError)):
        routes.tls_context(secure["pem"] + secure["pem"])


def test_an_uncertain_join_post_is_never_retried_on_another_route(tmp_path, monkeypatch):
    """A timed-out POST may already have created membership; retrying rotates its token."""
    monkeypatch.setattr(routes, "join_route", lambda *args: ("http://selected.invalid", {}))
    calls = []
    class Client:
        def __init__(self, *args, **kwargs):
            calls.append(args[0])
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def join(self, *args, **kwargs):
            raise HubError("join response was lost")
    monkeypatch.setattr(onboard, "HubClient", Client)
    with pytest.raises(HubError, match="response was lost"):
        onboard.join_session("https://original.invalid#invite", start_daemon=False)
    assert calls == ["http://selected.invalid"]


async def test_route_changes_preserve_original_authority_and_use_a_new_pool(profile, secure, monkeypatch):
    """A new certificate cannot widen trust through a connection pooled under the old pin."""
    original = "https://original.invalid"
    metadata = dict(session_id=profile.session_id, secure_local_url=secure["url"],
                    local_certificate=secure["pem"], public_url=original,
                    local_url="http://127.0.0.1:9")
    routes.remember(profile, metadata, original_url=original)
    profile.url = secure["url"]
    first = routes.options(profile)["verify"]
    assert routes.remember(profile, metadata, original_url="http://wrong.invalid") is False
    assert routes.load(profile)["original_user_url"] == original
    assert routes.options(profile)["verify"] is not first
    # A response that started before switching URL/token/pin has no authority
    # to repopulate routes, even when it says the same session id.
    old = (profile.url, profile.token)
    profile.token = "replacement"
    assert routes.remember(profile, metadata, expected=old) is False


async def test_discovered_plain_http_routes_never_become_legacy_fallback(profile, monkeypatch):
    """A remote hub's localhost refers to this guest, not to the original host."""
    routes.remember(profile, {"session_id": profile.session_id,
        "public_url": "http://attacker.invalid", "local_url": "http://127.0.0.1:9"},
        original_url="https://original.invalid")
    monkeypatch.setattr(routes, "trusted_local", lambda *args: "")
    tried = []
    async def healthy(candidate, *args, **kwargs):
        tried.append(candidate)
        return True
    monkeypatch.setattr(routes, "healthy", healthy)
    assert await routes.select(profile) == "https://original.invalid"
    assert tried == ["https://original.invalid"]


async def test_a_stale_response_cannot_replace_the_new_route_snapshot(profile):
    """The old route may answer after a reconnect has selected another authority."""
    daemon = Daemon(profile)
    async def handle(request):
        profile.url = "https://new.invalid"
        return httpx.Response(200, json={"participants": [], "routes": {
            "session_id": profile.session_id, "public_url": "https://old.invalid"}})
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            await daemon._refresh_snapshot(client)
        assert daemon.snapshot == {}
        assert routes.load(profile) == {}
    finally:
        daemon.inbox.close()


def test_corrupt_or_nonregular_route_files_are_bounded(profile):
    """A FIFO must not freeze reconnect; an oversized document must not allocate freely."""
    file = profile.dir / "routes.json"
    file.write_bytes(b"x" * (routes.MAX_ROUTE_BYTES + 1))
    assert routes.load(profile) == {}
    file.unlink()
    if hasattr(os, "mkfifo"):
        os.mkfifo(file)
        assert routes.load(profile) == {}


async def test_malformed_candidate_types_preserve_the_valid_original_fallback(profile, monkeypatch):
    """A matching session id is not evidence that a local JSON record is well formed."""
    (profile.dir / "routes.json").write_text(json.dumps({"session_id": profile.session_id,
        "original_user_url": "https://original.invalid", "public_url": {"bad": 1},
        "secure_local_url": ["bad"], "local_certificate": 42}))
    monkeypatch.setattr(routes, "trusted_local", lambda *args: "")
    async def healthy(*args, **kwargs):
        return True
    monkeypatch.setattr(routes, "healthy", healthy)
    assert await routes.select(profile) == "https://original.invalid"


def test_shared_registry_permissions_cannot_authorize_plaintext_credentials(profile, tmp_path, monkeypatch):
    """Public machine/user strings do not prevent a planted loopback service record."""
    if not hasattr(os, "getuid"):
        pytest.skip("POSIX permission check")
    from collab import peers
    directory = tmp_path / "peers"
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(directory))
    record = peers.announce(session_id=profile.session_id, name="host", role="host",
        url="https://public.invalid", local_url="http://127.0.0.1:43210",
        repo="/unused", home="/unused", invite="invite")
    assert routes.trusted_local(profile.session_id, invite="invite") == "http://127.0.0.1:43210"
    directory.chmod(0o777)
    assert routes.trusted_local(profile.session_id, invite="invite") == ""
    directory.chmod(0o700)
    record.chmod(0o666)
    assert routes.trusted_local(profile.session_id, invite="invite") == ""


async def test_a_hinted_public_fallback_checks_session_before_the_join_post(monkeypatch):
    """A stale tunnel now serving another session must not receive the old invite."""
    monkeypatch.setattr(routes, "private_records", lambda *args: [])
    async def wrong_session(*args, **kwargs):
        return False
    monkeypatch.setattr(routes, "healthy", wrong_session)
    with pytest.raises(ValueError, match="no invite was submitted"):
        await asyncio.to_thread(routes.join_route,
            "https://public.invalid?collab_session=s_expected#invite", "https://public.invalid", "invite")


async def test_a_pin_change_closes_the_old_daemon_pool_and_restarts_the_stream(profile, secure, tmp_path, monkeypatch):
    """Creating a new SSLContext is insufficient while an SSE pool stays open."""
    from collab.client import daemon as module
    await asyncio.to_thread(server_context, tmp_path / "replacement", "127.0.0.1")
    original = "https://public.invalid"
    profile.url = secure["url"]
    metadata = dict(session_id=profile.session_id, secure_local_url=profile.url,
                    local_certificate=secure["pem"], public_url=original)
    routes.remember(profile, metadata, original_url=original)
    daemon = Daemon(profile)
    entered, cancelled, restarted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    clients = []
    real_client = httpx.AsyncClient
    def handle(request):
        if request.url.path.endswith("compatibility"):
            return httpx.Response(200, stream=httpx.ByteStream(
                json.dumps({"protocol_major": 2, "version": "2.1.2"}).encode()))
        if request.url.path.endswith("identity"):
            # An unread stream, as on the wire: `json=` cannot be read raw, which
            # is no answer, and no answer is no longer taken for an older hub.
            return httpx.Response(200, stream=httpx.ByteStream(
                json.dumps({"session_id": profile.session_id, "term": 1}).encode()))
        if request.url.path.endswith("/health"):        # what every hub says to anybody, and the listener asks first
            return httpx.Response(200, stream=httpx.ByteStream(json.dumps({"session_id": profile.session_id}).encode()))
        return httpx.Response(200, json={"participants": [], "routes": metadata})
    def factory(*args, **kwargs):
        client = real_client(*args, **kwargs, transport=httpx.MockTransport(handle))
        clients.append(client)
        return client
    async def select(*args):
        return profile.url
    async def stream(client):
        if len(clients) == 1:
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        else:
            restarted.set()
            daemon._stop.set()
    monkeypatch.setattr(module.httpx, "AsyncClient", factory)
    monkeypatch.setattr(module, "BACKOFF_START", .001)
    monkeypatch.setattr(routes, "select", select)
    monkeypatch.setattr(daemon, "_stream_once", stream)
    monkeypatch.setattr(daemon, "_revive_hub_if_host", lambda: None)
    monkeypatch.setattr(daemon, "_follow_url_change", lambda: None)
    task = asyncio.create_task(daemon._connect_forever())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        metadata["local_certificate"] = read_certificate(tmp_path / "replacement")
        await daemon._refresh_snapshot(daemon._http)
        await asyncio.wait_for(restarted.wait(), 1)
        await asyncio.wait_for(task, 1)
        assert cancelled.is_set() and clients[0].is_closed
        assert len(clients) == 2
    finally:
        daemon._stop.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        daemon.inbox.close()


@pytest.mark.parametrize("candidate", ["http://user:pass@host", "file:///tmp/secret", "https://host/#secret",
    "http://host/?token=secret", "http://host:0", "http://host\n.invalid", "http://host:99999"])
def test_route_urls_cannot_smuggle_credentials_or_request_targets(candidate):
    assert routes.url(candidate) == ""


def test_a_feed_left_for_the_hubs_new_certificate_is_no_failure(profile, monkeypatch):
    """The first connection to a hub that moved is dropped by us, to be made again with its new certificate. It was
    counted, and doubled a pause that the hub's absence had already made long. A hub that changes each time is counted."""
    from collab.client import daemon as module
    daemon, said, asked = Daemon(profile), [], []

    class Stop:
        def is_set(self):
            return len(said) == 7

        async def wait(self):
            raise asyncio.TimeoutError          # a pause that is over at once; what it would have been is in `said`

    async def select(_profile):
        asked.append(1)
        return profile.url if len(asked) > 3 else ""       # away three times, then found

    async def snapshot(_client):
        daemon._route_changed.set()

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(routes, "select", select)
    monkeypatch.setattr(module, "check_host", nothing)
    for name, what in (("_stop", Stop()), ("_refresh_snapshot", snapshot), ("_stream_once", nothing),
                       ("_revive_hub_if_host", lambda: None), ("_follow_url_change", lambda: None)):
        monkeypatch.setattr(daemon, name, what)
    monkeypatch.setattr(module.diagnostics, "log", lambda event, **kw: event == "feed_dropped" and said.append(
        (kw["failures"], kw["retry_in"])))
    try:
        asyncio.run(daemon._connect_forever())
    finally:
        daemon.inbox.close()
    assert said == [(1, 0.5), (2, 1.0), (3, 2.0), (3, 0.5), (4, 0.5), (5, 1.0), (6, 2.0)]


@pytest.mark.parametrize("way", ["plain", "tls", "proxy"])
def test_a_route_check_ends_at_a_length_and_not_at_its_deadline(tmp_path, monkeypatch, way):
    """«103» without an end is no body, so the limit on the body never saw it: the check read for its whole deadline.
    Measured in this thread, deadline 3 s: 3.02 s of CPU before, 0.02 to 0.03 s after."""
    import socket
    import threading
    import time
    from stand_in import hang_up
    context = server_context(tmp_path / "tls", "127.0.0.1") if way == "tls" else None
    server = socket.create_server(("127.0.0.1", 0))
    base = f"{'https' if way == 'tls' else 'http'}://127.0.0.1:{server.getsockname()[1]}"
    verify = routes.tls_context(read_certificate(tmp_path / "tls")) if way == "tls" else True
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    if way == "proxy":
        monkeypatch.setenv("http_proxy", base)
        base = "http://hub.invalid"
    asked = []

    def flood():
        try:
            conn = server.accept()[0]
            conn = context.wrap_socket(conn, server_side=True) if context else conn
            asked.append(conn.recv(65536))
            while True:
                conn.sendall(b"HTTP/1.1 103 Early Hints\r\n\r\n" * 2000)
        except OSError:
            pass
    peer = threading.Thread(target=flood, daemon=True)
    peer.start()
    try:
        began, used = time.monotonic(), time.thread_time()
        assert asyncio.run(routes.healthy(base, "s_test", verify=verify, timeout=3)) is False
        took, used = time.monotonic() - began, time.thread_time() - used
    finally:
        hang_up(server)
    peer.join(5)
    assert b"/health" in asked[0] and took < 2 and used < 1


def _pauses(profile, monkeypatch, *, took=0, away=0, live=0):
    """The pauses of a listener whose route check fails; with `live`, the fifth drop is of a feed live for so long."""
    import time
    from collab.client import daemon as module
    daemon, said, clock = Daemon(profile), [], [1000.0]

    class Clock:
        monotonic = staticmethod(lambda: clock[0])
        time = staticmethod(lambda: clock[0])

        def __getattr__(self, name):
            return getattr(time, name)

    class Stop:
        def is_set(self):
            return len(said) == 7

        async def wait(self):
            raise asyncio.TimeoutError

    async def select(_profile):
        clock[0] += took
        return profile.url if live and len(said) == 4 else ""

    async def stream(_client):
        daemon.connected_since, daemon._away_since = clock[0], None
        clock[0] += live
        raise RuntimeError("the hub went away")

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(module, "time", Clock())
    monkeypatch.setattr(routes, "select", select)
    monkeypatch.setattr(module, "check_host", nothing)
    for name, what in (("_stop", Stop()), ("_refresh_snapshot", nothing), ("_stream_once", stream),
                       ("_revive_hub_if_host", lambda: None), ("_follow_url_change", lambda: None),
                       ("_away_since", clock[0] - away)):
        monkeypatch.setattr(daemon, name, what, raising=False)
    monkeypatch.setattr(module.diagnostics, "log", lambda event, **kw: event == "feed_dropped" and said.append(
        kw["retry_in"]))
    try:
        asyncio.run(daemon._connect_forever())
    finally:
        daemon.inbox.close()
    return said


#: A route check that failed, and how: how long it took, how long the hub has been away, and the pauses it brings.
@pytest.mark.parametrize("took, away, pauses", [
    (0, 0, [0.5, 1.0, 2.0, 4.0, 4.0, 4.0, 4.0]), (5, 0, [0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 30.0]),
    (0, 400, [0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 30.0])])
def test_a_check_that_failed_at_once_needs_no_long_rest(profile, monkeypatch, took, away, pauses):
    """How long a listener took to come back once its hub was well again, in seconds: median of eight (the longest).

        the hub, before             2.4.3        the long pause   this one      CPU at the first time, in the same order
        «103» without end, 10 s     8.7 (35)     11 (35)          2.8 (4.3)     44 %, 8.1 %, 4.6 %
        «503», 10 s                 16 (23)      12 (17)          1.1 (2.9)     0.2 %, 0.6 %, 0.7 %
        «103» without end, 60 s     25 (36)      9.8 (27)         2.6 (4.2)     15 %, 0.7 %, 1.1 %
        «503», 60 s                 17 (33)      17 (36)          2.1 (5.3)     0.2 %, 0.6 %, 0.7 %

    A listener whose hub is well uses 0.4 %, 1.0 % and 1.1 % in the same run.

    A check that took its time, and a hub that has been away for longer than `QUICK_FOR`, keep the long pause."""
    from collab.client import daemon as module
    assert _pauses(profile, monkeypatch, took=took, away=away) == pauses
    assert module.QUICK_CAP == 4.0


@pytest.mark.parametrize("live, first", [(31, 0.5), (3, 4.0)])
def test_an_absence_begins_with_a_short_pause_whatever_the_last_one_ended_with(profile, monkeypatch, live, first):
    """Only a stream that ended without an error reset the pause: a listener that had been live for hours waited as long
    for its hub's next restart as at the end of the absence before. One that was live for a moment only still does."""
    assert _pauses(profile, monkeypatch, live=live)[4] == first


def test_nobody_is_sent_for_a_new_link_before_a_minute(profile, monkeypatch):
    """Eight failures were a minute; with the short pause they are less than half of one."""
    import time
    daemon = Daemon(profile)
    monkeypatch.setattr(daemon, "_hub_address", lambda: "")
    try:
        daemon.state, daemon.failures, daemon._away_since = "reconnecting", 9, time.monotonic() - 30
        assert daemon._hint() == ""
        daemon._away_since -= 31
        assert "fresh link" in daemon._hint()
    finally:
        daemon.inbox.close()
