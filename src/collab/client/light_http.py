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

WHOSE HUB IT IS, IS ASKED ON THE CONNECTION THAT CARRIES THE TOKEN (`_Asked`),
as `asks_first` does for httpx and which cannot serve here: it stands on
httpcore. This module was written beside that rule and not under it: `check`
asked on one connection and the token went on the next, the later reads of a
round asked nothing, and a hub on this machine was read through whatever proxy
the environment named, with the host's own token (2026-12-24).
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
from typing import Any, NamedTuple


class LightError(RuntimeError):
    """The read did not give an answer: unreachable, refused (`status`), or too large."""

    def __init__(self, message: str, status: int = 0, retry_after: str = "") -> None:
        super().__init__(message)
        self.status, self.retry_after = status, retry_after
        #: What ended it, where nothing answered (`unreached`). Not chained: a traceback of it says nothing more to a person.
        self.ended_by: BaseException | None = None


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
            raise _late(LATE, not self.taken)
        self.sock.settimeout(min(self.timeout, left))
        try:
            got = self.raw.readinto(buffer) or 0
        except TimeoutError:
            raise _late(LATE if self.until - time.monotonic() <= 0.001 else
                        f"no answer in {self.timeout:g} s", not self.taken) from None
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


def _late(words: str, silent: bool) -> LightError:
    """Out of time: `silent` where not one byte had come, which is a host out of reach (`unreached`) and no matter of its version."""
    error = LightError(words)
    error.ended_by = TimeoutError(words) if silent else None
    return error


#: The question on a connection, a second try with it, and the pause between: `asks_first.SECONDS` and `PAUSE`.
ASKING = 5.0
PAUSE = 0.25


class _Ends(LightError):
    """It proved to be the host and ended that connection (`asks_first.Ends`)."""


class _Unsaid(LightError):
    """Whoever answers did not say whose hub it is. Its `status` stays 0: a 404 here says nothing of the route that was
    to be read, and the callers take one for «this hub has no such route»."""


def _connect(until: float, timeout: float, address: Any, _timeout: Any = None, source: Any = None) -> Any:
    """`socket.create_connection` with the exchange's clock.

    Name resolution is the one step no clock here covers: `getaddrinfo` blocks
    as long as the system's resolver does. Connecting tries each address in turn
    with what is left, where the library gives EVERY address the whole timeout."""
    failed: Exception | None = None
    for family, kind, proto, _, place in socket.getaddrinfo(*address, 0, socket.SOCK_STREAM):
        left = until - time.monotonic()
        if left <= 0:
            raise _late(LATE, True)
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


class _Question(NamedTuple):
    """Is this `session`'s hub? Asked of `base`. `apart`: on a connection of its own just before the one that is used."""

    base: str
    session: str
    apart: bool = False
    known: Any = None               # what is kept of its host (`host_term.known`), to be shown at a plain address of the network
    token: str = ""                 # whose question that is; it goes out as a digest of its digest


class _Asked:
    """One of http.client's connections that asks before its request goes out, in the same terms as `asks_first`:
    another session's name is an answer; a bad answer is asked about once more on a new connection; and one that ends
    the connection after its answer is connected to again and not asked again, since milliseconds lie between – but where the
    host's key has to be shown: there it is refused (`_Ends`)."""

    question: _Question | None = None
    bounds: tuple[float, float, int]

    def request(self, method: str, url: str, body: Any = None, headers: Any = None, **kw: Any) -> None:
        if self.question is not None:
            until = min(self.bounds[0], time.monotonic() + ASKING)
            try:
                self._ask(url, headers or {}, until)
            except (_Unsaid, _Ends):
                self.close()
                if time.monotonic() + PAUSE >= until:
                    raise
                time.sleep(PAUSE)
                self._ask(url, headers or {}, until)
            if self.question.apart:
                self.close()                        # http.client opens another for the request
        super().request(method, url, body, headers or {}, **kw)

    def _ask(self, url: str, headers: Any, until: float) -> None:
        from ..compatibility import (ASKED_TOO_OFTEN, ENDS_EACH, SESSION_ROUTES, SESSION_UNPROVEN, HostProof, by_a_proxy, in_the_open, named_session, not_shown,
                                     request_headers)
        from ..protocol import EXT_PREFIX
        from .hub_client import WRONG_SESSION
        path, maximum = SESSION_ROUTES[-1]
        proof, known = None, self.question.known
        if (getattr(known, "key", "") or getattr(known, "unread", "") or getattr(known, "pinned", False)) and in_the_open(self.question.base):
            proof = HostProof(self.question.session, known, self.question.token, base=self.question.base)
            if proof.unread or proof.pinned or url.startswith("http"):  # whole: a proxy is to pass it on, and the next one may go to another host
                raise LightError(proof.why if proof.unread or proof.pinned else by_a_proxy(self.question.base))
            path, maximum = proof.asked("/identity"), SESSION_ROUTES[0][1]
        where = self.question.base + EXT_PREFIX + path
        if not url.startswith("http"):              # whole only where a proxy is to pass it on
            where = "/" + where.partition("://")[2].partition("/")[2]
        shown = {name: value for name, value in headers.items() if name.lower() == "proxy-authorization"}
        usual, self.response_class = self.response_class, functools.partial(_Response, (until, self.bounds[1], maximum))
        try:
            super().request("GET", where, None, request_headers(
                extra={**shown, "Accept": "application/json", "Accept-Encoding": "identity"}))
            with self.getresponse() as response:
                status, answer = response.status, response.read(maximum + 1)
            said = json.loads(answer) if status == 200 and len(answer) <= maximum else None
            named = named_session(status, said)
        except Exception as exc:  # noqa: BLE001 – unreachable, silent, too large, not JSON: nobody said
            why = str(exc) if isinstance(exc, LightError) else type(exc).__name__
            raise _Unsaid(f"{SESSION_UNPROVEN} ({why})") from None
        finally:
            self.response_class = usual
        if proof is not None and status in (404, 429):
            raise LightError(not_shown(proof.file) if status == 404 else ASKED_TOO_OFTEN)
        if not named:
            raise _Unsaid(f"{SESSION_UNPROVEN} ({f'it answered {status}' if status != 200 else 'its answer names no session'})")
        if named != self.question.session:
            raise LightError(WRONG_SESSION)
        if proof is not None:
            proof.take(status, said)
            if proof.fault == "stale":
                from . import host_term
                raise LightError(host_term.said_of(known))
            if proof.fault:
                raise LightError(proof.why)
            # NOT ON ANOTHER CONNECTION THAN THIS ONE, which http.client would open by itself (`asks_first.Ends`).
            if self.sock is None or self.question.apart:
                raise _Ends(ENDS_EACH)


class _Plain(_Asked, http.client.HTTPConnection):
    pass


class _Secure(_Asked, http.client.HTTPSConnection):
    pass


def _bounded(connection: Any, bounds: tuple[float, float, int], question: _Question | None, *args: Any, **kw: Any) -> Any:
    """One of http.client's connections, connecting and reading under `bounds`:
    (until, timeout, maximum), as `_Clocked` takes them."""
    made = connection(*args, **kw)
    made.bounds, made.question = bounds, question
    made.response_class = functools.partial(_Response, bounds)
    made._create_connection = functools.partial(_connect, *bounds[:2])
    return made


class _Http(urllib.request.HTTPHandler):
    def __init__(self, bounds: tuple[float, float, int], question: _Question | None) -> None:
        super().__init__()
        self.how = bounds, question

    def http_open(self, req: Any) -> Any:
        return self.do_open(functools.partial(_bounded, _Plain, *self.how), req)


class _Https(urllib.request.HTTPSHandler):
    def __init__(self, bounds: tuple[float, float, int], context: Any, question: _Question | None) -> None:
        super().__init__(context=context)
        self.how, self.trusted = (bounds, question), context

    def https_open(self, req: Any) -> Any:
        return self.do_open(functools.partial(_bounded, _Secure, *self.how), req, context=self.trusted)


def _opener(bounds: tuple[float, float, int], context: Any, question: _Question | None = None, *,
            direct: bool = False) -> urllib.request.OpenerDirector:
    """An opener of only the handlers a hub needs.

    NOT `build_opener`: it adds an `HTTPSHandler` whatever the address, and that
    builds a TLS context with the system's whole CA bundle – about 0.25 MiB, in
    a reference cycle, so nothing frees it until a full collection. An idle
    viewer polling a plain `http://` hub went from 28 to 54-59 MiB in ten
    minutes of polls, past the plan's 45 (2026-12-21).

    `direct`, FOR AN ADDRESS OF THIS MACHINE, whatever proxy the environment
    names, as `HubClient` goes: one elsewhere cannot reach it, and the read
    handed it the token all the same, every ten seconds while a dashboard was
    open."""
    opener = urllib.request.OpenerDirector()
    wanted = [_Http(bounds, question), _NoRedirect(),
              urllib.request.HTTPDefaultErrorHandler(), urllib.request.HTTPErrorProcessor()]
    if not direct:
        wanted.append(urllib.request.ProxyHandler())
    if context is not None:
        wanted.append(_Https(bounds, context, question))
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
    later reads of one poll round, after its first read made that check: it
    leaves out the term and its proof. Which session it is, is asked on every
    connection that carries a token, with it or without."""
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
    of the host (`check`) for the exchange this is part of; the connection is
    asked all the same."""
    return _get(profile, path, params=params, maximum=maximum, token=getattr(profile, "token", "") or None,
                timeout=timeout, deadline=deadline, raw=True)


def check(profile: Any, *, timeout: float = 5.0, deadline: float = 15.0) -> int | None:
    """The host at `profile.url` is a compatible hub, answering for
    `profile.session_id`; asked without credentials. The same cases as
    `HubClient.host_session`: `/identity`, else `/health`; one that names no
    session is refused like one that did not answer (R6-6). A mismatch
    raises `LightError` with `WRONG_SESSION` and never names the other session;
    a former host of this session, with `host_term.said` (H6.1). Returns the term
    the host proved, if it did."""
    from ..compatibility import ENTRANCE_ONLY, SESSION_ROUTES, HostProof, in_the_open, incompatibility
    from . import host_term
    from .hub_client import WRONG_SESSION
    from ..protocol import EXT_PREFIX
    kept, until = host_term.known(getattr(profile, "dir", None)), time.monotonic() + deadline
    if kept.pinned and in_the_open(str(profile.url)):
        raise LightError(ENTRANCE_ONLY)                 # not so much as which version it is
    try:
        peer = _get(profile, f"{EXT_PREFIX}/compatibility", maximum=64 * 1024, token=None,
                    timeout=timeout, deadline=until - time.monotonic())
    except LightError as exc:
        from . import unreached
        raise LightError(unreached.said(str(profile.url), exc.ended_by, getattr(profile, "dir", None))
                         or f"cannot establish host compatibility; no bearer was sent ({exc})") from None
    from ..routes import vouched
    if reason := incompatibility(peer, role="host", vouched=vouched(profile)):
        raise LightError(reason + "; no bearer was sent")
    expected = str(getattr(profile, "session_id", "") or "")
    if not expected:
        return None
    if kept.key and in_the_open(str(profile.url)):
        # EACH READ THAT CARRIES A TOKEN ASKS FOR IT ON ITS OWN CONNECTION there (`_Asked`), and one proof is enough: a host counts them.
        return None
    proof = None
    for tried in range(3):
        proof = HostProof(expected, host_term.known(getattr(profile, "dir", None)), str(getattr(profile, "token", "") or ""), proof, str(profile.url))
        for path, maximum in SESSION_ROUTES:
            named = ""
            try:
                status, answer = 200, _get(profile, f"{EXT_PREFIX}{proof.asked(path)}", maximum=maximum, token=None,
                                           timeout=timeout, deadline=until - time.monotonic())
            except LightError as exc:
                status, answer, named = exc.status, None, exc.retry_after
            if proof.take(status, answer, named):
                break
        if not (wait := proof.ask_again_in(tried, until - time.monotonic())):
            break
        time.sleep(wait)
    if proof.fault == "stale":
        raise LightError(host_term.said(getattr(profile, "dir", None)))
    if proof.fault:
        raise LightError(WRONG_SESSION if proof.fault == "wrong" else proof.why)
    return proof.proved


def says_older(address: str) -> str:
    """What whoever answers at `address` says of an older protocol of its own, as the sentence to stand behind `compatibility.NOT_WHOLE`; "" for nothing of the kind. One public question
    on a connection of its own, 64 KiB, 2 s of silence and 4 s in all, and nobody's word is believed for it: it only says where to look."""
    from types import SimpleNamespace

    from ..compatibility import ON_THAT_WORD, PROTOCOL_MAJOR, SAYS_OLDER, other_major
    from ..protocol import EXT_PREFIX
    try:
        peer = _get(SimpleNamespace(url=address), f"{EXT_PREFIX}/compatibility", maximum=64 * 1024, token=None, timeout=2.0, deadline=4.0)
    except LightError:
        return ""
    return SAYS_OLDER.format(major=other_major(peer), ours=PROTOCOL_MAJOR) + ON_THAT_WORD if 0 < other_major(peer) < PROTOCOL_MAJOR else ""


def _get(profile: Any, path: str, *, params: dict[str, Any] | None = None, maximum: int,
         token: str | None, timeout: float, deadline: float, raw: bool = False) -> Any:
    from ..compatibility import request_headers
    from ..peers import is_loopback
    base = str(getattr(profile, "url", "") or "").rstrip("/")
    url = base + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    if not url.startswith(("http://", "https://")):
        raise LightError("not an http(s) address")
    from ..routes import STILL_CHOOSING, still_choosing
    if token and still_choosing(getattr(profile, "dir", None), base):
        raise LightError(STILL_CHOOSING)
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
    session = str(getattr(profile, "session_id", "") or "")
    from . import host_term
    question = _Question(base, session, known=host_term.known(getattr(profile, "dir", None)), token=token) if token and session else None

    def opened() -> Any:
        # A new one each time: urllib rewrites a request that goes through a proxy.
        request = urllib.request.Request(url, headers=request_headers(
            token, extra={"Accept": "application/json", "Accept-Encoding": "identity"}))
        return _opener((until, timeout, maximum), context, question, direct=is_loopback(url)).open(
            request, timeout=max(min(timeout, until - time.monotonic()), 0.001))
    data = bytearray()
    try:
        try:
            answer = opened()
        except (ConnectionError, urllib.error.URLError) as exc:
            # ENDED AFTER THE QUESTION WITHOUT A WORD: something in front of the hub allows one answer a connection and
            # does not say so. Each read had one to itself and worked there. Every request here is a GET, so it may go twice.
            if question is None or not isinstance(getattr(exc, "reason", exc), ConnectionError) \
                    or isinstance(getattr(exc, "reason", exc), ConnectionRefusedError):
                raise
            question = question._replace(apart=True)
            answer = opened()
        with answer as response:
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
        raise LightError(f"failed ({exc.code}): {said}", exc.code, str(exc.headers.get("Retry-After") or "")) from None
    except LightError:
        raise
    except Exception as exc:  # noqa: BLE001 – unreachable, reset, TLS, timeout: no answer
        silent = LightError(f"no answer ({type(exc).__name__})")
        silent.ended_by = exc
        raise silent from None
    if raw:
        return bytes(data)
    try:
        return json.loads(bytes(data))
    except (ValueError, RecursionError) as exc:
        raise LightError(f"not JSON ({type(exc).__name__})") from None
