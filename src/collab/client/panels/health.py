"""HEALTH: the session's machinery, as the daemon, the station and the snapshot report it.

Each line says where its figure came from; what nobody reports is said to
be unknown rather than drawn as fine – except the lines that only exist when
something is wrong (an outbox, lost records, a journal error, a listener
left running): an older daemon or station that does not report them draws
nothing, never a reassurance it did not give.
"""
from __future__ import annotations

import time

from ... import unheard
from . import Context, Line, flow
from .needs_you import whole
from .told import _quote


def _outbox(ctx: Context) -> Line | None:
    box = (ctx.status or {}).get("operations")
    if not isinstance(box, dict):
        return None
    queued = whole(box.get("queued"))
    if not queued:
        return None
    age = whole(box.get("oldest_age_s"))
    size = whole(box.get("queued_bytes"))
    kept = box.get("messages")
    if isinstance(kept, list) and kept and isinstance(kept[0], dict):
        # WHAT ITS PERSON ASKED TO HAVE SAID LATER, by its words: they may no longer want it said.
        from ..kept import line
        try:
            n = max(whole(box.get("messages_waiting")) or 0, len(kept))
            return ("message " + line(kept[0]) + (f" · and {n - 1} more: collab send --kept" if n > 1 else "")
                    + (f" · {queued - n} waiting for the hub beside" if queued > n else ""), "warn")
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            pass
    return (f"outbox: {queued} waiting for the hub" + (f" · oldest {age}s" if age else "")
            + (f" · {max(1, size // 1024)} KiB" if size else ""), "warn")


def _queue(ctx: Context) -> list[Line]:
    """The goals held for this participant's agent, and what each waits for: its queue."""
    from ..goal_delivery import said_of_waiting, waiting_for
    found = (ctx.held_goals or {}).get("waiting")
    return [(said_of_waiting(str(row.get("goal_id"))[:40], waits), "text") for row in (found if isinstance(found, list) else [])[:4]
            if isinstance(row, dict) and (waits := waiting_for({"waits_for": row.get("for")}))]


#: What `daemon_figures.tunnel` calls the state of a host's tunnel, in words. HEALTH drew the record itself:
#: «tunnel: {'state': 'none', 'kind': 'non…», on every host's first screen.
TUNNELS = {"none": ("none", "dim"), "up": ("up", "text"), "absent": ("no address yet", "warn"), "unknown": ("not known", "warn")}


def _tunnel(ctx: Context) -> Line:
    """The daemon's figure in words. An older daemon sent one word, which is drawn as it came; anything of another
    shape is «not known», and never the structure itself."""
    status = ctx.status or {}
    found = status.get("tunnel") or status.get("tunnel_state")
    if not found:
        return ("tunnel: not reported", "dim")
    if isinstance(found, str):
        return (f"tunnel: {found}", "text")
    state = found.get("state") if isinstance(found, dict) else None
    kind = found.get("kind") if isinstance(found, dict) and isinstance(found.get("kind"), str) else ""
    by = f" ({kind})" if kind not in ("", "none") else ""
    if state == "error":
        why = found.get("error") if isinstance(found.get("error"), str) else ""
        return (f"tunnel{by}: failed" + (f" – {why}" if why else ""), "bad")
    if state == "none" and found.get("why") == "no_ngrok":
        return ("tunnel: none – this session stays on this machine", "dim")
    said, tone = TUNNELS.get(state, TUNNELS["unknown"]) if isinstance(state, str) else TUNNELS["unknown"]
    return (f"tunnel{by}: {said}", tone)


def _record(ctx: Context) -> Line | None:
    """The DAEMON's diagnostic record (status.json), else this viewer's own."""
    diag = (ctx.status or {}).get("diagnostics")
    source = "daemon"
    if not isinstance(diag, dict):
        diag, source = ctx.diagnostics or {}, "viewer"
    if not diag:
        return None
    lost = sum(whole(diag.get(k)) or 0 for k in ("lost", "queue_dropped", "cap_dropped"))
    error = diag.get("last_error") if isinstance(diag.get("last_error"), str) else ""
    state = "recording" if diag.get("recording") is True else "off"
    text = f"diagnostics ({source}): {state}"
    if lost:
        text += f" · {lost} record{'s' if lost != 1 else ''} lost"
    if error:
        text += f" · last error {error}"
    return (text, "warn" if lost or error else "dim")


def _station(ctx: Context) -> list[Line]:
    station = ctx.station or {}
    out: list[Line] = []
    error = station.get("journal_error")
    if isinstance(error, str) and error:
        out.append((f"station journal unreadable ({error}): launches cannot be checked"
                    " · collab check", "bad"))
    left = station.get("listener_left")
    if isinstance(left, list):
        names = [str(slot) for slot in left if isinstance(slot, str) and slot][:6]
        if names:
            # LEFT, NOT ORPHANED: the station leaves a listener running when it
            # could not tell whether its agent is still at work (no drivable
            # terminal, or a pane never stamped) – so the line says exactly
            # that, and prescribes nothing.
            out.append(("listener left running for " + ", ".join(names)
                        + ": whether its agent is there could not be told", "warn"))
    return out


def _reviews(ctx: Context) -> list[Line]:
    """The open issues, the newest two on rows of their own – the panel
    is narrow – and the disputes this reader may see."""
    from .needs_you import _name, whole
    out: list[Line] = []
    found = ctx.reviews if isinstance(ctx.reviews, dict) else {}
    looked = _looked(ctx)
    if found.get("none") and looked is not None and looked[0].startswith(NO_LOOK):
        return [(f"reviews: none yet, the first look within {ctx.status['review']['every']:.0f} s", "dim")]
    if found.get("none"):
        out.append(("reviews: nobody is assigned any", "dim"))
    count = whole(found.get("open"))
    if count:
        out.append((f"open issues: {count}" + ("+" if found.get("more_open") else "") + (", the newest:" if count > 2 else ""), "warn"))
        for row in (found.get("issues") or [])[:2]:
            if isinstance(row, dict):
                state = "unreachable" if row.get("issue") == "recovery" else "asked" if row.get("state") == "asked" else "not asked"
                # WHAT IT IS, where it is not a participant: a goal and a task may
                # carry the same id, and are two issues.
                kind = row.get("subject_kind")
                subject = _name(ctx, row.get("subject")) if kind in (None, "participant") else \
                    f"{str(kind)[:12]} {str(row.get('subject') or '')[:40]}"
                out.append((f"  {subject} {str(row.get('condition') or '?')[:40]} ({state})", "text"))
    count = whole((ctx.disputes or {}).get("open"))
    if count:
        yours = sum(1 for row in ctx.disputes.get("rows") or [] if isinstance(row, dict) and row.get("yours"))
        out.append((f"disputes: {count}" + (f" · {yours} yours to decide" if yours else " you may see"),
                    "warn" if yours else "text"))
    if looked is not None:
        out.append(looked)
    return out


#: Seconds past the second look in a row that did not come before HEALTH says so.
#: One missed is a daemon that was busy; the half minute is how seldom this
#: panel is drawn again while nothing else moves (`dashboard._frame_key`).
LATE_S = 30


NO_LOOK = "reviews: no look yet"


def _looked(ctx: Context) -> Line | None:
    """When this machine's daemon last looked at those it reviews, and how often it does.

    A CLOCK TIME, NOT AN AGE, and no «next in 12 s»: a figure that counts would have the
    whole frame built every second for this line alone. Nothing where the daemon does not
    run or does not say: its last look is no sign that there will be another."""
    from ..review_status import figures
    found = figures(ctx.status or {}, running=ctx.daemon_state == "live")
    if found is None:
        return None
    if not found["on"]:
        return ("reviews: off on this machine", "dim")
    every, last = ctx.status["review"]["every"], found["last_pass_at"]
    if every > 1e9:                     # no setting reaches it, and a file may say anything
        return None
    if last is None:
        return (f"{NO_LOOK}, every {every:.0f} s", "dim")
    late = time.time() - last > 2 * every + LATE_S
    at = time.strftime("%H:%M:%S", time.localtime(last))
    return (f"reviews{' LATE' if late else ''}: looked {at}, every {every:.0f} s"
            + (" · did not see everything" if found["saw_everything"] is False else ""), "warn" if late else "dim")


#: A route verdict older than this is not «verified» now: it is «last checked …
#: ago». The hub checks a healthy route every 60 s (route_probe.HEALTHY_EVERY);
#: five of those missed is a check that has stopped, not a quiet one.
ROUTE_FRESH_S = 300

ROUTE_FAULTS = {"unreachable": "UNREACHABLE", "redirected": "REDIRECTED", "bad_answer": "A BAD ANSWER"}


def _span(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    if seconds < 90:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min"
    if seconds < 172800:
        return f"{seconds // 3600} h"
    return f"{seconds // 86400} d"


def _number(value) -> float | None:
    return float(value) if type(value) in (int, float) and value == value and abs(value) < 1e12 else None


def _route(ctx: Context) -> Line | None:
    """The hub's own check of the public route (M5.5), from the HOST's snapshot only.

    The AGE is always said, and only an age the snapshot can prove: `age_s`
    when the hub sends it, else `at` measured against the snapshot's own
    `server_time` when both are wall-clock times, plus how old the snapshot is
    here. A verdict older than ROUTE_FRESH_S is «last checked … ago», and one
    whose age cannot be told is never called «verified» – it says so.
    """
    check = ctx.snapshot.get("route_check")
    if not isinstance(check, dict):
        return None                                  # a guest, or an older hub: nothing new
    from ...protocol import scrub
    state = check.get("state") if isinstance(check.get("state"), str) else ""
    tunnel = (getattr(ctx, "status", None) or {}).get("tunnel")
    # NO TUNNEL IS NOT NO ADDRESS: one that its owner leads here is checked like any other, and until then it is said to be unchecked.
    if isinstance(tunnel, dict) and tunnel.get("state") == "none" and not tunnel.get("address") \
            and (state == "unchecked" or tunnel.get("why") == "no_ngrok"):
        return None                                  # no route of this machine's that anybody could check, or that was to be there
    if state == "unchecked":
        return ("public route: not checked yet (the hub's own check)", "dim")
    server = _number(ctx.snapshot.get("server_time"))
    fetched = _number(ctx.snapshot.get("fetched_at"))
    since_fetch = max(0.0, ctx.now - fetched) if fetched else 0.0
    age = _number(check.get("age_s"))
    at = _number(check.get("at"))
    if age is None and at and server and at > 1e9:
        age = max(0.0, server - at)
    age = None if age is None else age + since_fetch
    nxt = _number(check.get("next_in_s"))
    next_at = _number(check.get("next_at"))
    if nxt is None and next_at and server and next_at > 1e9:
        nxt = next_at - server - since_fetch
    when = f"{_span(age)} ago" if age is not None else "age not reported"
    detail = " ".join(scrub(str(check.get("detail") or "")).split())[:60]
    if state == "verified":
        if age is None:
            return (f"public route: verified, {when} (the hub's own check)", "warn")
        if age > ROUTE_FRESH_S:
            return (f"public route: last checked {when} (verified then)", "warn")
        return (f"public route: verified {when} (the hub's own check)", "good")
    if state == "wrong_session":
        return (f"public route: answers for ANOTHER SESSION · {when}", "bad")
    if state == "rate_limited":
        return (f"public route: rate-limited by other callers · {when}", "text")
    if state in ROUTE_FAULTS:
        tries = check.get("failures") if type(check.get("failures")) is int else None
        extra = ", ".join(x for x in (f"{tries} tries" if tries else "",
                                      f"next in {_span(nxt)}" if nxt is not None and nxt > 0 else "") if x)
        return (f"public route: {ROUTE_FAULTS[state]}" + (f" ({extra})" if extra else "")
                + f" · {when}" + (f" · {detail}" if detail else ""), "bad")
    return (f"public route: an answer this build does not know · {when}", "warn")


#: A copy this old that also lacks something is a warning. The standby takes a new one a minute after a change, where it is up
#: and reached (`standby.LEAST_GAP`); a few rounds that failed are not said as a fault.
COPY_LATE_S = 600.0
#: An answer older than this is said with its age: the hub is asked every minute (`dashboard.STANDING_EVERY`).
STANDING_OLD_S = 180.0


def _standing(ctx: Context) -> Line | None:
    """Whether another machine keeps a copy of the session, and how old that is: what is lost if the host is.

    By the hub's own answer to every member (`GET /replica`, `collab standby status`). None where it was not heard yet, and where
    nobody is here from another machine: then there is none who could keep one, and «none» would be a fault that is none.
    The age is by the hub's clock, which wrote the time of the copy."""
    said = ctx.standing
    if not said:
        return None
    late = ctx.now - ctx.standing_at
    heard = f" · as of {_span(late)} ago" if late > STANDING_OLD_S else ""
    found = said.get("standby")
    people = [p for p in ctx.snapshot.get("participants") or [] if isinstance(p, dict)]
    if not isinstance(found, dict):
        elsewhere = {p.get("machine_id") for p in people if p.get("machine_id")} - {ctx.local_machine}
        return (f"standby: none · only the host holds this session{heard}", "dim") if elsewhere and ctx.local_machine else None
    who = next((str(p.get("name") or "?") for p in people if p.get("id") == found.get("participant")), "somebody who left")
    who += " (this machine)" if found.get("participant") == ctx.me_id else ""
    state, copied, behind = found.get("state"), _number(found.get("copied_at")), found.get("behind")
    if state == "removed":
        return (f"standby: {who} has left the session, and nobody else keeps a copy{heard}", "warn")
    if state == "excluded":
        return (f"standby: {who} is sent nothing: this session's policy keeps private rooms on the host{heard}", "warn")
    if state == "other_version":
        return (f"standby: {who} cannot take over: its collab is of another version than the host's{heard}", "warn")
    if state not in ("ready", "behind", "incomplete", "empty"):
        # WHAT IS NOT KNOWN IS NEVER SHOWN AS GOOD: «its copy is 5 min old» stood here for a standby that could not take over.
        what = f"the hub calls it {_quote(state, 40)}, which this build does not know" if isinstance(state, str) and state else "the hub does not say whether it can take over"
        return (f"standby: {who} · {what}{heard}", "warn")
    if copied is None:
        return (f"standby: {who} · no copy has arrived there yet{heard}", "warn")
    age = max(0.0, ctx.now - (_number(said.get("ahead")) or 0.0) - copied)
    lacks = f"{behind} event{'' if behind == 1 else 's'} since" if type(behind) is int and behind > 0 else ""
    if state == "incomplete":
        lacks = " · ".join(filter(None, (lacks, "shared files are missing from it")))
    return (f"standby: {who} · its copy is {_span(age)} old, {lacks or 'nothing has happened since'}{heard}",
            "warn" if state == "incomplete" or lacks and age > COPY_LATE_S else "text")


def warnings(ctx: Context) -> list[Line]:
    """Of what the panel says, what no size may hide."""
    return [line for line in said(ctx) if line[1] in ("bad", "warn")]


def render(ctx: Context, width: int, height: int) -> list[Line]:
    """All of it where it fits, the long lines over the rows to spare. Where it does not: WHAT IS WRONG FIRST, and how
    much more there is. In order, four rows of a panel showed that the daemon was live and not that a launch could not be checked."""
    lines = said(ctx)
    if len(lines) > height:
        # WITH WHAT STANDS UNDER IT: «  goal g_1 holder_blocked» is of «open issues: 1», and stood by itself under «standby».
        blocks: list[list[Line]] = []
        for line in lines:
            if blocks and line[0].startswith("  "):
                blocks[-1].append(line)
            else:
                blocks.append([line])
        blocks.sort(key=lambda block: all(tone not in ("bad", "warn") for _, tone in block))
        lines = [line for block in blocks for line in block]
    if len(lines) > height > 1:
        left = lines[height - 1:]
        wrong = sum(tone in ("bad", "warn") for _, tone in left)
        # AND THAT SOME OF THEM ARE: «+8 more» in the tone of what is well stood for four warnings of five.
        lines = [*lines[:height - 1], (f"{wrong} more wrong, +{len(left)} in all · key 5" if wrong else f"+{len(left)} more · key 5",
                                       "warn" if wrong else "dim")]
    return flow(lines, width, height)


def said(ctx: Context) -> list[Line]:
    snap = ctx.snapshot
    people = [p for p in snap.get("participants") or [] if isinstance(p, dict)]
    quiet = sum(1 for p in people if p.get("connected") and unheard.since(p) is not None)
    online = sum(1 for p in people if p.get("connected")) - quiet
    host = snap.get("host") or "unknown"
    you_host = " (you)" if host and host == ctx.me_name else ""
    # THE TERM ONLY ONCE IT TELLS SOMETHING: 1 is the host it began with. It is the highest that was PROVED to this machine.
    term = ctx.standing.get("term")
    moved = f" · term {term}" if type(term) is int and term > 1 else ""
    lines: list[Line] = [(f"host: {host}{you_host}{moved} · daemon {ctx.daemon_state}",
                          "good" if ctx.daemon_state == "live" else "warn")]
    from ..away import lines as away_lines, seen
    if away := seen(ctx.status, state=ctx.daemon_state):
        lines += [(text, "warn" if n == 0 else "text") for n, text in enumerate(away_lines(away, ctx.now))]
    lines.append((f"online: {online} of {len(people)}" + (f" · {quiet} not heard from" if quiet else "") if people else "online: no roster yet",
                  "warn" if quiet else "text"))
    lines.append(_tunnel(ctx))
    if (route := _route(ctx)) is not None:
        lines.append(route)
    if (standing := _standing(ctx)) is not None:
        lines.append(standing)
    lines += _station(ctx)
    lines += _reviews(ctx)
    if (line := _outbox(ctx)) is not None:
        lines.append(line)
    lines += _queue(ctx)
    if (own := ctx.own_agents or {}).get("line") and not own.get("left"):
        lines.append((str(own["line"]), "dim"))
    if "paused" not in snap:
        lines.append(("assignments: not reported by this hub", "dim"))
    elif isinstance(snap.get("paused"), dict):
        lines.append(("goals, launches and wakes: PAUSED – see NEEDS YOU", "warn"))
    else:
        lines.append(("assignments: running", "good"))
    providers = (ctx.status or {}).get("providers")
    worker = providers.get("worker") if isinstance(providers, dict) else None
    if isinstance(worker, dict) and worker.get("state") == "off":
        lines.append(("worker: off", "dim"))
    elif isinstance(worker, dict):
        state = worker.get("state") if isinstance(worker.get("state"), str) else "unknown"
        who = "direct to you" if worker.get("delivery") == "direct" else "the worker"
        lines.append((f"worker: {state} · messages read by {who}",
                      "good" if state == "ok" and who == "the worker" else "warn"))
    elif isinstance(providers, dict):
        lines.append(("worker: none", "dim"))
    else:
        lines.append(("providers: not reported yet", "dim"))
    if (line := _record(ctx)) is not None:
        lines.append(line)
    return lines
