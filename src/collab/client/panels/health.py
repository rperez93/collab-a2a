"""HEALTH: the session's machinery, as the daemon, the station and the snapshot report it.

Each line says where its figure came from; what nobody reports is said to
be unknown rather than drawn as fine – except the lines that only exist when
something is wrong (an outbox, lost records, a journal error, a listener
left running): an older daemon or station that does not report them draws
nothing, never a reassurance it did not give.
"""
from __future__ import annotations

from . import Context, Line
from .needs_you import whole


def _outbox(ctx: Context) -> Line | None:
    box = (ctx.status or {}).get("operations")
    if not isinstance(box, dict):
        return None
    queued = whole(box.get("queued"))
    if not queued:
        return None
    age = whole(box.get("oldest_age_s"))
    size = whole(box.get("queued_bytes"))
    return (f"outbox: {queued} waiting for the hub" + (f" · oldest {age}s" if age else "")
            + (f" · {max(1, size // 1024)} KiB" if size else ""), "warn")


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


def render(ctx: Context, width: int, height: int) -> list[Line]:
    snap = ctx.snapshot
    people = [p for p in snap.get("participants") or [] if isinstance(p, dict)]
    online = sum(1 for p in people if p.get("connected"))
    host = snap.get("host") or "unknown"
    you_host = " (you)" if host and host == ctx.me_name else ""
    lines: list[Line] = [(f"host: {host}{you_host} · daemon {ctx.daemon_state}",
                          "good" if ctx.daemon_state == "live" else "warn")]
    lines.append((f"agents online {online}/{len(people)}" if people else "agents: no roster yet", "text"))
    tunnel = (ctx.status or {}).get("tunnel") or (ctx.status or {}).get("tunnel_state")
    lines.append((f"tunnel: {tunnel}" if tunnel else "tunnel: not reported", "text" if tunnel else "dim"))
    lines += _station(ctx)
    if (line := _outbox(ctx)) is not None:
        lines.append(line)
    if "paused" not in snap:
        lines.append(("assignments: not reported by this hub", "dim"))
    elif isinstance(snap.get("paused"), dict):
        lines.append(("assignments: PAUSED – see NEEDS YOU", "warn"))
    else:
        lines.append(("assignments: running", "good"))
    providers = (ctx.status or {}).get("providers")
    worker = providers.get("worker") if isinstance(providers, dict) else None
    if isinstance(worker, dict):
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
