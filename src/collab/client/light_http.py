"""A bounded JSON GET for the dashboard's background reads, without httpx.

WHY NOT `HubClient`. The dashboard's ten-second polls and its one read at open
(private intake, the session's record) were the first thing in the viewer to
import httpx – 9.9 MB resident – and to build an httpx client with the system
CA bundle – another 4.7 MB. The idle 8-participant dashboard went from 33 MiB
to 46–52 MiB (bisected to 4447ace1, the intake poll) and past the plan's
45 MiB (4.13). The standard library's `urllib` and `ssl` cost 2.7 MB here.

Three bounds, and all three sit UNDER http.client, where the bytes come off the
socket (`_Clocked`): one deadline for the whole read, with the questions asked
before it; a cap on the head; a cap on what crosses the wire for a body of
`maximum` bytes. Above it they missed what http.client reads by itself – the
status line, the headers, an error's body – and a peer sending a byte every few
seconds there held the poll's thread for as long as it liked (review R6-10).
Redirects are not followed (a hub that redirects is not
answering); the protocol headers are the client's own (`request_headers`);
the secure local route's pinned certificate comes from `routes.options`, the
same choice `HubClient` makes, and a plain `http://` address builds no TLS
context at all.
"""
from __future__ import annotations

import functools
import http.client
import io
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class LightError(RuntimeError):
    """The read did not give an answer: unreachable, refused (`status`), or too large."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


#: Bytes read per chunk.
CHUNK = 64 * 1024

#: The largest head accepted, status line and headers together. http.client
#: allows a hundred lines of 64 KiB and keeps them all: 98 of them took a bare
#: process from 28 to 78 MiB, against the 45 MiB this module exists to keep the
#: whole viewer under. A hub's own head, through a tunnel, is under 2 KiB.
MAX_HEAD = 32 * 1024

#: Bytes that may cross the wire per byte of body allowed, for a chunked answer:
#: a body sent one byte a chunk costs six. Beyond it the sizes and extensions of
#: chunks are the traffic, which a cap on the body alone never counts.
WIRE_PER_BYTE = 8

#: What is read of an error's body: a code and a sentence.
ERROR_BODY = 4096


class _Clocked(io.RawIOBase):
    """A socket's reader that ends when the exchange's time or bytes are spent.

    BEFORE EACH READ the socket is given what is left of the deadline, or the
    per-read `timeout` if that is less: a peer that sends nothing is given up
    on at the deadline, and one that sends a byte at a time is too, because
    every byte comes back through here."""

    def __init__(self, raw: Any, sock: Any, until: float, timeout: float, maximum: int) -> None:
        self.raw, self.sock, self.until, self.timeout = raw, sock, until, timeout
        self.taken, self.wire = 0, MAX_HEAD + maximum * WIRE_PER_BYTE
        self.in_head = True

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        left = self.until - time.monotonic()
        if left <= 0:
            raise LightError(LATE)
        self.sock.settimeout(min(self.timeout, left))
        try:
            got = self.raw.readinto(buffer) or 0
        except TimeoutError:
            raise LightError(LATE if self.until - time.monotonic() <= 0.001 else
                             f"no answer in {self.timeout:g} s") from None
        self.taken += got
        if self.in_head and self.taken > MAX_HEAD:
            raise LightError(f"the answer's headers are over {MAX_HEAD // 1024} KiB")
        if self.taken > self.wire:
            raise LightError("the answer is far larger on the wire than the body it carries")
        return got

    def close(self) -> None:
        if not self.closed:
            self.raw.close()
            super().close()


LATE = "no whole answer before the deadline"


def _connect(until: float, timeout: float, address: Any, _timeout: Any = None, source: Any = None) -> Any:
    """`socket.create_connection` with the exchange's clock.

    Name resolution is the one step no clock here covers: `getaddrinfo` blocks
    as long as the system's resolver does. Connecting tries each address in turn
    with what is left, where the library gives EVERY address the whole timeout."""
    failed: Exception | None = None
    for family, kind, proto, _, place in socket.getaddrinfo(*address, 0, socket.SOCK_STREAM):
        left = until - time.monotonic()
        if left <= 0:
            raise LightError(LATE)
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(min(timeout, left))
            sock.connect(place)
            return sock
        except OSError as exc:
            failed = exc
            sock.close()
    raise failed or OSError("no address")


class _Response(http.client.HTTPResponse):
    def __init__(self, bounds: tuple[float, float, int], sock: Any, *args: Any, **kw: Any) -> None:
        super().__init__(sock, *args, **kw)
        self.clocked = _Clocked(self.fp.detach(), sock, *bounds)
        self.fp = io.BufferedReader(self.clocked)

    def begin(self) -> None:
        super().begin()
        self.clocked.in_head = False


def _bounded(connection: Any, bounds: tuple[float, float, int], *args: Any, **kw: Any) -> Any:
    """One of http.client's connections, connecting and reading under `bounds`:
    (until, timeout, maximum), as `_Clocked` takes them."""
    made = connection(*args, **kw)
    made.response_class = functools.partial(_Response, bounds)
    made._create_connection = functools.partial(_connect, *bounds[:2])
    return made


class _Http(urllib.request.HTTPHandler):
    def __init__(self, bounds: tuple[float, float, int]) -> None:
        super().__init__()
        self.bounds = bounds

    def http_open(self, req: Any) -> Any:
        return self.do_open(functools.partial(_bounded, http.client.HTTPConnection, self.bounds), req)


class _Https(urllib.request.HTTPSHandler):
    def __init__(self, bounds: tuple[float, float, int], context: Any) -> None:
        super().__init__(context=context)
        self.bounds, self.trusted = bounds, context

    def https_open(self, req: Any) -> Any:
        return self.do_open(functools.partial(_bounded, http.client.HTTPSConnection, self.bounds), req,
                            context=self.trusted)


def _opener(bounds: tuple[float, float, int], context: Any) -> urllib.request.OpenerDirector:
    """An opener of only the handlers a hub needs.

    NOT `build_opener`: it adds an `HTTPSHandler` whatever the address, and that
    builds a TLS context with the system's whole CA bundle – about 0.25 MiB, in
    a reference cycle, so nothing frees it until a full collection. An idle
    viewer polling a plain `http://` hub went from 28 to 54-59 MiB in ten
    minutes of polls, past the plan's 45 (2026-12-21)."""
    opener = urllib.request.OpenerDirector()
    wanted = [urllib.request.ProxyHandler(), _Http(bounds), _NoRedirect(),
              urllib.request.HTTPDefaultErrorHandler(), urllib.request.HTTPErrorProcessor()]
    if context is not None:
        wanted.append(_Https(bounds, context))
    for handler in wanted:
        opener.add_handler(handler)
    return opener


#: The system's trust, loaded once: the same 0.25 MiB, for a hub on a public
#: `https://` address, was built again by every request.
_SYSTEM_TRUST: list[Any] = []


def _system_trust() -> Any:
    if not _SYSTEM_TRUST:
        import ssl
        _SYSTEM_TRUST.append(ssl.create_default_context())
    return _SYSTEM_TRUST[0]


#: What `get_json` says of an answer with more than `marks`.
TOO_MANY = "the hub's answer holds more values than this reads"


def get_json(profile: Any, path: str, *, params: dict[str, Any] | None = None, maximum: int,
             timeout: float = 5.0, deadline: float = 15.0, checked: bool = False, marks: int | None = None) -> Any:
    """GET `path` on this profile's hub, as JSON. Raises `LightError`, never anything else.

    `marks`: refuse an answer with more commas and opening brackets than this BEFORE it is parsed.
    A value of JSON has one of them before it, so there are no more values than that; and parsed,
    small values take many times the memory of their text, which `maximum` bounds.

    BEFORE THE TOKEN LEAVES, the host is asked – without it – whether it is a
    compatible Collab hub and whether it answers for this profile's session
    (`check`), as `HubClient` does (L8). `checked=True` is for the second and
    later reads of one poll round, after its first read made that check."""
    token = getattr(profile, "token", "") or None
    # ONE CLOCK for the question and the read it precedes: four requests with a
    # deadline each would hold the poll's thread four times as long.
    until = time.monotonic() + deadline
    term = check(profile, timeout=timeout, deadline=deadline) if token and not checked else None
    answer = _get(profile, path, params=params, maximum=maximum, token=token,
                  timeout=timeout, deadline=until - time.monotonic(), raw=marks is not None)
    if marks is not None:
        if sum(map(answer.count, (b",", b"[", b"{"))) > marks:
            raise LightError(TOO_MANY)
        try:
            answer = json.loads(answer)
        except (ValueError, RecursionError):
            raise LightError("the hub's answer is not JSON") from None
    if term:
        from . import host_term             # after the token was accepted, never before
        host_term.remember(getattr(profile, "dir", None), term, str(getattr(profile, "url", "") or ""))
    return answer


def get_bytes(profile: Any, path: str, *, params: dict[str, Any] | None = None, maximum: int,
              timeout: float = 5.0, deadline: float = 15.0) -> bytes:
    """GET `path` as it is, under the same bounds. The caller has made the check
    of the host (`check`) for the exchange this is part of."""
    return _get(profile, path, params=params, maximum=maximum, token=getattr(profile, "token", "") or None,
                timeout=timeout, deadline=deadline, raw=True)


def check(profile: Any, *, timeout: float = 5.0, deadline: float = 15.0) -> int | None:
    """The host at `profile.url` is a compatible hub, answering for
    `profile.session_id`; asked without credentials. The same cases as
    `HubClient.host_session`: `/identity`, else `/health`; a hub SHOWN to name
    no session proceeds, one that did not answer does not (R6-6). A mismatch
    raises `LightError` with `WRONG_SESSION` and never names the other session;
    a former host of this session, with `host_term.said` (H6.1). Returns the term
    the host proved, if it did."""
    from ..compatibility import SESSION_ROUTES, HostProof, incompatibility
    from . import host_term
    from .hub_client import WRONG_SESSION
    from ..protocol import EXT_PREFIX
    until = time.monotonic() + deadline
    try:
        peer = _get(profile, f"{EXT_PREFIX}/compatibility", maximum=64 * 1024, token=None,
                    timeout=timeout, deadline=until - time.monotonic())
    except LightError as exc:
        raise LightError(f"cannot establish host compatibility; no bearer was sent ({exc})") from None
    if reason := incompatibility(peer, role="host"):
        raise LightError(reason + "; no bearer was sent")
    expected = str(getattr(profile, "session_id", "") or "")
    if not expected:
        return None
    proof = HostProof(expected, host_term.known(getattr(profile, "dir", None)), str(getattr(profile, "token", "") or ""))
    for path, maximum in SESSION_ROUTES:
        try:
            status, answer = 200, _get(profile, f"{EXT_PREFIX}{proof.asked(path)}", maximum=maximum, token=None,
                                       timeout=timeout, deadline=until - time.monotonic())
        except LightError as exc:
            status, answer = exc.status, None
        if proof.take(status, answer):
            break
    if proof.fault == "stale":
        raise LightError(host_term.said(getattr(profile, "dir", None)))
    if proof.fault:
        raise LightError(WRONG_SESSION if proof.fault == "wrong" else proof.why)
    return proof.proved


def _get(profile: Any, path: str, *, params: dict[str, Any] | None = None, maximum: int,
         token: str | None, timeout: float, deadline: float, raw: bool = False) -> Any:
    from ..compatibility import request_headers
    url = str(getattr(profile, "url", "") or "").rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    if not url.startswith(("http://", "https://")):
        raise LightError("not an http(s) address")
    until = time.monotonic() + deadline
    context = None
    if url.startswith("https://"):
        import ssl
        try:
            from ..routes import options
            context = options(profile).get("verify")
        except Exception:  # noqa: BLE001 – no route record: the default context below
            context = None
        if not isinstance(context, ssl.SSLContext):
            context = _system_trust()
    opener = _opener((until, timeout, maximum), context)
    request = urllib.request.Request(url, headers=request_headers(
        token, extra={"Accept": "application/json",
                                                      "Accept-Encoding": "identity"}))
    data = bytearray()
    try:
        with opener.open(request, timeout=max(min(timeout, until - time.monotonic()), 0.001)) as response:
            if response.headers.get("Content-Encoding", "identity") != "identity":
                raise LightError("the hub sent a compressed answer")
            while True:
                # read1, NOT read: `read(n)` waits until n bytes or the end, so a
                # hub sending a byte at a time kept it past any deadline (probed).
                chunk = response.read1(CHUNK) if hasattr(response, "read1") else response.read(CHUNK)
                if not chunk:
                    break
                if len(data) + len(chunk) > maximum:
                    raise LightError(f"answer over {maximum // 1024} KiB")
                data.extend(chunk)
    except urllib.error.HTTPError as exc:
        # The STATUS is the answer; its words are read under the same clock and
        # dropped if they do not come, so a 404 that drips is still a 404.
        try:
            with exc:
                said = exc.read(ERROR_BODY).decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            said = ""
        raise LightError(f"failed ({exc.code}): {said}", exc.code) from None
    except LightError:
        raise
    except Exception as exc:  # noqa: BLE001 – unreachable, reset, TLS, timeout: no answer
        raise LightError(f"no answer ({type(exc).__name__})") from None
    if raw:
        return bytes(data)
    try:
        return json.loads(bytes(data))
    except (ValueError, RecursionError) as exc:
        raise LightError(f"not JSON ({type(exc).__name__})") from None
