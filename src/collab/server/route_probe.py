"""Is the hub reachable at its public address, as THIS session? (M5.5, the hub half)

A live tunnel process is not a working route: the provider can drop the
forwarding, a reserved domain can land on another machine's tunnel, a shared
proxy can lose this session's path. The only honest answer is to ask the
public address from outside the process — and to ask in a way that cannot
leak anything or hang anything:

* NO CREDENTIALS. The probe sends no bearer, no invite, no cookie: the URL is
  cut to scheme, host and path, its query and fragment dropped (an invite
  travels in a fragment), and the request goes to the identity route, which
  answers `{session_id, term}` to anybody.
* NO REDIRECTS. A 3xx is a route that points somewhere else; following it
  would ask a third party. It is reported, not followed.
* THREE LIMITS, three jobs (CLAUDE.md, «Always measure»): `MAX_BYTES` on the
  answer (memory), the deadline on the whole exchange (CPU and wall), and the
  deadline enforced while nothing arrives — the read runs on a thread and the
  CALLER watches the clock, because a blocking read cannot enforce a deadline
  by itself. A silent server costs the deadline and nothing else.
* A MATCHING SESSION ID IS A ROUTING CHECK ONLY. It says the address serves
  this session; it is not authority, and nothing here adopts an address.
  `wrong_session` means stop: another session answers at this address.

`probe(public_url, session_id)` is the one function the daemon's half
(restore on resume, `url-changed` verified before adoption, standby fallback)
calls. It never raises; it returns a `Verdict`.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from ..protocol import EXT_PREFIX

IDENTITY_PATH = f"{EXT_PREFIX}/identity"

#: The whole exchange, connect to last byte. The plan's figure: long enough
#: for a provider's edge on a slow link, short enough that a resume waiting on
#: it is not mistaken for a hang.
DEADLINE = 5.0

#: The identity answer is about 60 bytes; 4 KiB is the plan's ceiling and
#: leaves room for a proxy's headers, never for a roster.
MAX_BYTES = 4096

#: How often the watcher probes a healthy route, and how it backs off after a
#: failure: 5 s doubling to 5 min (plan 4.10 «Retries back off»).
HEALTHY_EVERY = 60.0
RETRY_FIRST, RETRY_MAX = 5.0, 300.0

#: Verdict states.
VERIFIED, WRONG_SESSION, UNREACHABLE, REDIRECTED, BAD_ANSWER, RATE_LIMITED = (
    "verified", "wrong_session", "unreachable", "redirected", "bad_answer", "rate_limited")


def clock() -> float:
    """Seconds since boot, the time asleep INCLUDED where the system can say.

    Linux's `time.monotonic()` stops while the machine is suspended, so a
    verdict from before the lid was closed read «verified 4 s ago» in the
    morning (review R6-16). Only for ages and the watcher's schedule: a probe's
    own deadline stays on `monotonic`, or a suspend in mid-probe would spend it."""
    boot = getattr(time, "CLOCK_BOOTTIME", None)
    return time.monotonic() if boot is None else time.clock_gettime(boot)


#: The detail of the one verdict that is not a probe's.
TUNNEL_DOWN = "the tunnel is not running"


@dataclass(frozen=True)
class Verdict:
    state: str
    detail: str
    wall: float

    @property
    def ok(self) -> bool:
        return self.state == VERIFIED


def target(public_url: str) -> str | None:
    """The identity URL for `public_url`: scheme, host and path only — never a
    query or a fragment, which is where an invite travels. None for anything
    that is not an http(s) URL with a host."""
    try:
        parts = urlsplit(str(public_url).strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1],
                       parts.path.rstrip("/") + IDENTITY_PATH, "", ""))


def probe(public_url: str, session_id: str, *, deadline: float = DEADLINE,
          maximum: int = MAX_BYTES) -> Verdict:
    """Ask `public_url` which session it serves. Bounded; never raises."""
    began = time.monotonic()
    url = target(public_url)
    if url is None:
        return Verdict(BAD_ANSWER, "not an http(s) address", 0.0)
    out: queue.Queue = queue.Queue(maxsize=1)
    cancel = threading.Event()
    holder: dict[str, Any] = {}

    def fetch() -> None:
        import httpx
        try:
            with httpx.Client(timeout=deadline, follow_redirects=False, trust_env=False) as client:
                holder["client"] = client
                with client.stream("GET", url, headers={"Accept": "application/json",
                                                        "Accept-Encoding": "identity"}) as response:
                    if 300 <= response.status_code < 400:
                        out.put((REDIRECTED, f"answered {response.status_code}; not followed"))
                        return
                    data = bytearray()
                    for chunk in response.iter_raw():
                        if cancel.is_set():
                            return
                        if len(data) + len(chunk) > maximum:
                            out.put((BAD_ANSWER, f"answer over {maximum} bytes"))
                            return
                        data.extend(chunk)
                    out.put(("answer", (response.status_code, bytes(data))))
        except Exception as exc:                              # noqa: BLE001
            out.put((UNREACHABLE, type(exc).__name__))

    worker = threading.Thread(target=fetch, name="route-probe", daemon=True)
    worker.start()
    try:
        state, value = out.get(timeout=max(0.0, deadline - (time.monotonic() - began)))
    except queue.Empty:
        cancel.set()
        client = holder.get("client")
        if client is not None:
            try:
                client.close()                                # unblocks the read
            except Exception:                                 # noqa: BLE001
                pass
        return Verdict(UNREACHABLE, f"no answer within {deadline:g} s", time.monotonic() - began)
    wall = time.monotonic() - began
    if state != "answer":
        return Verdict(state, str(value), wall)
    status, body = value
    if status == 429:
        # STRANGERS SHARE A BUCKET (review r3 F12): behind a provider that
        # forwards no client address, every caller of /identity is one
        # address, and 60 anonymous requests a minute make the hub's own probe
        # see 429. The route answered — it is not «unreachable».
        return Verdict(RATE_LIMITED, "the address answered, rate-limited by other callers", wall)
    if status != 200:
        return Verdict(UNREACHABLE, f"answered {status}", wall)
    try:
        said = json.loads(body)
    except (ValueError, UnicodeError):
        return Verdict(BAD_ANSWER, "not JSON", wall)
    if not isinstance(said, dict) or not isinstance(said.get("session_id"), str):
        return Verdict(BAD_ANSWER, "no session id", wall)
    if said["session_id"] != session_id:
        # STOP: another session answers here. Nothing was sent that it could use.
        return Verdict(WRONG_SESSION, "wrong session at address", wall)
    return Verdict(VERIFIED, "public path verified from host", wall)


class Watcher:
    """The hub's record of its own public route: the last verdict, and when to
    ask again — every `HEALTHY_EVERY` while it holds, backing off from
    `RETRY_FIRST` to `RETRY_MAX` while it does not."""

    def __init__(self) -> None:
        self.last: Verdict | None = None
        self.at = 0.0
        self.failures = 0
        self.next_at = 0.0

    def due(self, now: float) -> bool:
        return now >= self.next_at

    def record(self, verdict: Verdict, now: float) -> None:
        self.last, self.at = verdict, now
        if verdict.state == RATE_LIMITED:
            # Its own state, asked again on the healthy cadence: not a failure,
            # and not a reason to back off as though the route were down.
            self.next_at = now + HEALTHY_EVERY
            return
        if verdict.ok:
            self.failures = 0
            self.next_at = now + HEALTHY_EVERY
        else:
            self.failures += 1
            self.next_at = now + min(RETRY_MAX, RETRY_FIRST * 2 ** (self.failures - 1))

    def tunnel_down(self, now: float) -> bool:
        """The hub KNOWS there is no tunnel: say so, and be due the moment there
        is one. True the first time, for the log.

        Not a probe that failed: nothing was asked, so it neither counts as a
        try nor backs off — a tunnel that came back on the same address would
        otherwise wait up to `RETRY_MAX` to be called verified. Until this was
        recorded the last «verified» just aged, drawn green for five minutes
        over a tunnel the hub had already seen die (review R6-15)."""
        first = self.last is None or self.last.detail != TUNNEL_DOWN
        self.last, self.at, self.next_at, self.failures = (
            Verdict(UNREACHABLE, TUNNEL_DOWN, 0.0), now, now, 0)
        return first

    def state(self, now: float | None = None) -> dict[str, Any]:
        """What the host's snapshot serves. AGES, not instants: `at` and
        `next_at` are `clock()` on the HUB's machine — seconds since the
        hub's machine booted — which no client can turn into anything; served
        raw, a verified route could only be drawn «age not reported». So the
        hub subtracts on its own clock, at the moment the snapshot is built,
        and the instants never leave it."""
        if self.last is None:
            return {"state": "unchecked"}
        now = clock() if now is None else now
        return {"state": self.last.state, "detail": self.last.detail,
                "age_s": round(max(0.0, now - self.at), 1),
                "next_in_s": round(max(0.0, self.next_at - now), 1),
                "failures": self.failures}


__all__ = ["DEADLINE", "IDENTITY_PATH", "MAX_BYTES", "Verdict", "Watcher", "clock", "probe", "target"]
