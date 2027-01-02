"""What a person at `collab resume` and `collab status` is told of the session's public address (M5.5).

THE HUB ASKS, WE READ. It asks its own public address from outside, with no credential (`server/route_probe`),
and its host's snapshot carries what came of it. Nothing here makes a request to a public address, adopts one,
or starts a tunnel; the words are HEALTH's, so that no two places say it differently.

«VERIFIED FROM THE HOST», never «verified»: the host's machine reached it. Whether a member's machine can is
that machine's to find out.
"""
from __future__ import annotations

import queue
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable

#: As long as a person waits at `collab resume`: a tunnel that comes back, and the hub's next question after it
#: (its first retry is 5 s after a failure).
WAITS = 15.0

#: How often a person is told what is known meanwhile, and how often the hub is asked.
SAYS_EVERY, ASKS_EVERY = 4.0, 1.0


def status_line(snapshot: dict[str, Any], now: float | None = None, status: dict[str, Any] | None = None) -> str:
    """`collab status`'s line, in HEALTH's words; "" for a guest, a hub that checks nothing, or a session with no public address to
    check, by the listener's own `status`."""
    from .panels.health import _route
    found = _route(SimpleNamespace(snapshot=snapshot, status=status, now=time.time() if now is None else now))
    return found[0].replace("verified ", "verified from the host ", 1).replace(" (the hub's own check)", "") if found else ""


def _reason(check: dict[str, Any]) -> str:
    from ..protocol import scrub
    detail = " ".join(scrub(str(check.get("detail") or "")).split())[:80]
    words = {"unreachable": "nothing answered at the public address", "redirected": "the public address points somewhere else",
             "bad_answer": "what answered is not a hub", "rate_limited": "too many others are asking the public address",
             "unchecked": "the hub has not asked yet"}.get(check.get("state"), "")
    if not check:
        return "the hub did not say"
    if check.get("state") == "verified":
        return "it was reached before this, and the hub has not asked again"
    if check.get("state") == "wrong_session":
        return "it answers for another session"
    return f"{words} ({detail})" if words and detail and detail != words else words or "an answer this build does not know"


def _holds(check: dict[str, Any]) -> bool:
    from .panels.health import ROUTE_FRESH_S
    age = check.get("age_s")
    return check.get("state") == "verified" and type(age) in (int, float) and 0 <= age <= ROUTE_FRESH_S


def after_resume(session_id: str, home: Any, say: Callable[[str], None], **limits: float) -> str:
    """`follow`, for the session just resumed under `home`; "" for one this participant does not host, whose
    public address is its host's to look after. Never raises: the resume it comes after has succeeded."""
    from pathlib import Path

    from ..config import SessionProfile
    from ..protocol import scrub
    from ..routes import options
    from ..server.session import HubConfig
    from .hub_client import HubClient
    try:
        cfg = HubConfig.load(session_id, Path(home))
        profile = SessionProfile.load_from(Path(home) / "sessions" / session_id)
        if cfg is None or profile is None or not profile.is_host:
            return ""
        if not cfg.public_url and cfg.tunnel_error and not cfg.no_tunnel:
            # NOTHING IS ON ITS WAY: the tunnel said no as the hub started.
            say(f"Session resumed locally – remote access unavailable: {' '.join(scrub(cfg.tunnel_error).split())[:200]}")
            return "unavailable"

        def fetch() -> dict[str, Any]:
            # The hub on this machine, by the profile's own checked address and pins.
            with HubClient(profile.url, profile.token, session=session_id, state_dir=profile.dir, timeout=5.0,
                           **options(profile)) as hub:
                return hub.bounded_snapshot()
        return follow(fetch, say, local_only=not cfg.public_url, **limits)
    except Exception as exc:                                  # noqa: BLE001
        say(f"the public address was not looked at ({type(exc).__name__}); `collab status` says how it is")
        return ""


def follow(fetch: Callable[[], dict[str, Any]], say: Callable[[str], None], *, local_only: bool = False,
           waits: float = WAITS, says_every: float = SAYS_EVERY, asks_every: float = ASKS_EVERY) -> str:
    """After a resume: say what is waited for, at once; what is known, every few seconds; and how it is, within
    `waits`. Answers "verified", "wrong_session", "unavailable", "local" or "left". Never raises, and changes
    nothing: the session is as resumed however this ends, a Ctrl-C included.

    `fetch` is the host's own snapshot, and it is asked ON A THREAD: a hub that takes the question and says
    nothing must not hold a person past `waits`."""
    if local_only:
        say("this session has no public address (local only), so there is nothing to wait for")
        return "local"
    began, answers, asked = time.monotonic(), queue.Queue(), 0.0
    check: dict[str, Any] = {}
    busy = False

    def ask() -> None:
        try:
            shot = fetch()
            found = shot.get("route_check") if isinstance(shot, dict) else None
            answers.put(found if isinstance(found, dict) else {})
        except Exception:                                     # noqa: BLE001 – no answer is an answer to the person waiting
            answers.put({})
    try:
        say(f"public address: waiting for the hub to reach it from outside (up to {waits:g} s; Ctrl-C stops the waiting, "
            "not the session)")
        said = began
        while (now := time.monotonic()) - began < waits:
            if not busy and (not asked or now - asked >= asks_every):
                busy, asked = True, now
                threading.Thread(target=ask, daemon=True, name="collab-route-follow").start()
            try:
                check = answers.get(timeout=max(0.01, min(0.2, waits - (now - began))))
                busy = False
            except queue.Empty:
                pass
            if _holds(check):
                say("public address: verified from the host")
                return "verified"
            if check.get("state") == "wrong_session":
                say("public address: it answers for ANOTHER SESSION, so nobody can join or come back to this one there")
                return "wrong_session"
            if time.monotonic() - said >= says_every:
                said = time.monotonic()
                say(f"  still waiting: {_reason(check)}")
    except KeyboardInterrupt:
        say("stopped waiting; the session is resumed, and `collab status` says how the public address is")
        return "left"
    after = check.get("next_in_s")
    again = (f" · next try {time.strftime('%H:%M', time.localtime(time.time() + after))}"
             if type(after) in (int, float) and 0 <= after < 86400 else "")
    say(f"Session resumed locally – remote access unavailable: {_reason(check)}{again}")
    return "unavailable"


__all__ = ["after_resume", "follow", "status_line"]
