"""HEALTH: the session's machinery, as the daemon and the snapshot report it.

Each line says where its figure came from; what nobody reports is said to
be unknown rather than drawn as fine.
"""
from __future__ import annotations

from . import Context, Line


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
    lines.append(("assignments: running · pause arrives in M3", "dim"))
    lines.append(("providers: not reported yet", "dim"))
    diag = ctx.diagnostics or {}
    if diag:
        lost = (diag.get("lost") or 0) + (diag.get("queue_dropped") or 0) + (diag.get("cap_dropped") or 0)
        state = "recording" if diag.get("recording") else "off"
        lines.append((f"diagnostics: {state}" + (f" · {lost} lost" if lost else ""),
                      "warn" if lost else "dim"))
    return lines
