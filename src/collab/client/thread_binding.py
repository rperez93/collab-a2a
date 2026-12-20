"""Thread binding (S2.4): a goal reaches the bound thread or nobody.

A participant's agent runs in one place — a tmux pane, a Codex thread — and a
goal meant for it must never land in whatever happens to be in that place
later. So this machine keeps a BINDING: a random `handle` and a `generation`,
and, privately, the target they stand for and the pins that prove it is still
the same (the pane's process by its start-time Stamp and command; the Codex
thread id).

THE HUB SEES ONLY THE HANDLE AND THE GENERATION. They are published in the
capability document (`binding: {handle, generation}`), and a goal names them as
its target (`thread`, `generation`). Never a pane id, a pid or a thread id:
those name things on this machine and say nothing anybody else needs.

REVALIDATED AT DELIVERY, NEVER AT QUEUEING. A goal waits; the pane's agent can
be replaced while it does. `revalidate` is asked at the moment of typing, and
anything that does not match — another handle, an older generation, a pane
whose process is not the one bound, a Codex thread that is no longer the one
armed — is `stale_target`, and nothing is typed.

When the target changes (a new pane, a new process in the same pane, another
Codex thread) the generation goes up: a goal addressed to the old generation
is refused, never delivered to the replacement.

SUPPORTED: `tmux-pane` (any agent in a pane, pinned by process and command)
and `codex-thread`. Everything else — Claude's or Antigravity's own session
addressing, a `listen` stream, an unknown adapter — answers `unsupported`
and says so, until the capability matrix (X0.3), measured on the real CLIs,
says what they can do.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any

SUPPORTED = ("tmux-pane", "codex-thread")

_lock = threading.Lock()


class Unsupported(RuntimeError):
    """This agent's thread cannot be bound: said to the person as is."""


def _path(profile: Any) -> Path:
    return Path(profile.dir) / "binding.json"


def decode(command: Any) -> dict[str, Any]:
    """The target a wake command addresses, or `Unsupported` saying why.

    The same shapes `remote_delivery.destination` decodes — the session
    adapters `collab wake set` writes — without its installed-executable
    check, which belongs to delivery: a binding only describes.
    """
    if not isinstance(command, list) or len(command) < 7 or command[1:4] != ["wake", "deliver", "--to"]:
        raise Unsupported("no session adapter is armed for this agent: `collab wake set --agent "
                          "tmux` (or codex) binds it")
    adapter, target = command[4], command[6]
    if adapter == "tmux" and len(command) == 11 and target and command[7] == "--expect-pid" \
            and str(command[8]).isdigit() and command[9] == "--expect-command" and command[10]:
        return {"adapter": "tmux-pane", "pane": target, "pid": int(command[8]),
                "command": command[10]}
    if adapter == "codex" and len(command) == 7 and target:
        return {"adapter": "codex-thread", "thread": target}
    if adapter == "listen":
        raise Unsupported("an agent that follows by `collab listen` has no thread a goal can be "
                          "typed into; arm a tmux or codex wake to bind it")
    raise Unsupported(f"goals cannot be bound to a {adapter} thread yet: only tmux panes and "
                      "Codex threads are, until the real CLIs have been measured (X0.3)")


def _pins(target: dict[str, Any]) -> dict[str, Any]:
    """What proves later that the target is still the same one."""
    if target["adapter"] == "tmux-pane":
        from .exclusive import stamp_for
        return {**target, "stamp": stamp_for(target["pid"]).encode()}
    return dict(target)


def load(profile: Any) -> dict[str, Any] | None:
    try:
        data = json.loads(_path(profile).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("handle"), str) \
            or type(data.get("generation")) is not int or not isinstance(data.get("target"), dict):
        return None
    return data


def _save(profile: Any, data: dict[str, Any]) -> None:
    from ..atomic import discard, scratch
    path = _path(profile)
    tmp = scratch(path)
    try:
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(path)
    finally:
        discard(tmp)


def _same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    keys = ("adapter", "pane", "pid", "command", "stamp", "thread")
    return all(a.get(k) == b.get(k) for k in keys)


def bind(profile: Any, command: Any) -> dict[str, Any]:
    """The binding for the thread `command` addresses: the same handle and
    generation while the target is the same, the next generation once it is
    not. Raises `Unsupported`."""
    target = _pins(decode(command))
    with _lock:
        current = load(profile)
        if current is not None and _same(current["target"], target):
            return current
        if target["adapter"] == "tmux-pane" and not _alive(target):
            # A WAKE ARMED ON A DEAD PROCESS IS NOT A NEW THREAD (review B).
            # The Stamp of a pid that has exited reads differently from the
            # one recorded while it ran, so this used to mint generation 2
            # still naming the dead pid — a generation that points at nobody,
            # to which every goal was then refused. Nothing new is bound until
            # the wake is armed on a live process (`rearm_if_replaced`).
            if current is not None:
                return current
            raise Unsupported("the armed pane's agent has exited: `collab start` from the new "
                              "agent in that pane, or `collab wake set --agent tmux`, binds it")
        data = {"handle": current["handle"] if current else "th_" + secrets.token_hex(12),
                "generation": (current["generation"] + 1) if current else 1,
                "target": target, "bound_at": time.time()}
        _save(profile, data)
        return data


def _alive(target: dict[str, Any]) -> bool:
    from .exclusive import decode as stamp_decode
    return stamp_decode(target.get("stamp") or "").alive()


def _inside(pid: int) -> bool:
    """Does this process run inside `pid`'s process tree? (Linux /proc.)"""
    here = os.getpid()
    for _ in range(64):
        if here == pid:
            return True
        try:
            fields = Path(f"/proc/{here}/stat").read_text().rsplit(")", 1)[1].split()
            here = int(fields[1])
        except (OSError, ValueError, IndexError):
            return False
        if here <= 1:
            return False
    return False


def rearm_if_replaced(profile: Any, *, pane: str | None = None, runner=None,
                      inside=None) -> str:
    """An agent replaced in its own pane re-arms the wake on itself.

    Review A: the pane's process was replaced (tmux respawn-pane, the same
    environment, so the same participant), and the new agent's `collab start`
    left the wake on `--expect-pid <old pid>`: every later wake was refused by
    the pid guard, and nothing could be typed to the new agent at all.

    Re-armed ONLY when all hold: the armed wake is a tmux pane whose process
    has exited; the caller is IN that pane (`$TMUX_PANE`); and the caller runs
    inside the pane's NEW process tree — so it is that pane's new agent asking,
    not a stranger. The wake moves to the new process and command, and the
    binding to a NEW generation: a goal addressed to the replaced agent stays
    refused. Returns the sentence to say once, or "" when nothing changed.
    """
    from .. import wake
    from .daemon_files import DaemonPaths
    root = DaemonPaths(profile.dir).root
    config = wake.read_config(root)
    try:
        armed = decode(list(config.command))
    except Unsupported:
        return ""
    if armed["adapter"] != "tmux-pane":
        return ""
    if _alive(_pins(armed)):
        return ""
    here = pane if pane is not None else os.environ.get("TMUX_PANE", "")
    if not here or here != armed["pane"]:
        return ""
    pid, _mode, what = wake.pane_identity(here, runner)
    if not pid or not str(pid).isdigit() or int(pid) == armed["pid"] or not what:
        return ""
    if not (inside or _inside)(int(pid)):
        return ""
    command = wake.recipe("tmux").command(target=here, pid=str(pid), running=what,
                                          collab=str(config.command[0]))
    wake.write_config(root, wake.WakeConfig(**{**config.to_dict(), "command": command}))
    bound = bind_from_wake(profile)
    return (f"the agent in pane {here} was replaced (process {armed['pid']} → {pid}): the wake now "
            f"reaches the new one, thread generation {bound['generation']}; goals addressed to "
            "the replaced one are refused")


def bind_from_wake(profile: Any) -> dict[str, Any]:
    """Bind from the wake this participant has armed."""
    from .. import wake
    from .daemon_files import DaemonPaths
    return bind(profile, list(wake.read_config(DaemonPaths(profile.dir).root).command))


def public(binding: dict[str, Any] | None) -> dict[str, Any] | None:
    """All the hub is ever told: the handle and the generation."""
    if not binding:
        return None
    return {"handle": binding["handle"], "generation": binding["generation"]}


def revalidate(profile: Any, handle: str, generation: int) -> tuple[str, str]:
    """At the moment of delivery: ("ok", "") or ("stale_target" | "unsupported", why).

    Never at queueing. A goal names a handle and a generation; it is
    delivered only if this machine's binding is that handle at that
    generation AND the target it stands for is still the one bound.
    """
    current = load(profile)
    if current is None:
        return "stale_target", "this agent has no bound thread"
    if handle != current["handle"]:
        return "stale_target", "the goal names another thread"
    if generation != current["generation"]:
        return "stale_target", (f"the goal is for generation {generation}; the thread bound now "
                                f"is generation {current['generation']}")
    target = current["target"]
    if target.get("adapter") not in SUPPORTED:
        return "unsupported", f"a {target.get('adapter')} thread cannot take goals yet"
    try:
        armed = decode(_wake_command(profile))
    except Unsupported as exc:
        return "stale_target", f"the wake that addressed the thread is gone ({exc})"
    if any(armed.get(k) != target.get(k) for k in ("adapter", "pane", "pid", "command", "thread")):
        return "stale_target", "the wake now addresses another thread"
    if target["adapter"] == "tmux-pane":
        from .exclusive import decode as stamp_decode
        if not stamp_decode(target.get("stamp") or "").alive():
            return "stale_target", "the bound pane's agent is not the process that was bound"
    return "ok", ""


def _wake_command(profile: Any) -> list[str]:
    from .. import wake
    from .daemon_files import DaemonPaths
    return list(wake.read_config(DaemonPaths(profile.dir).root).command)


__all__ = ["SUPPORTED", "Unsupported", "bind", "bind_from_wake", "decode", "load", "public",
           "rearm_if_replaced", "revalidate"]
