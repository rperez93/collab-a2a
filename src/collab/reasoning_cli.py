"""`collab reasoning`: what this machine's reasoning turns are doing, and the owner's word to go on after a stop.

    collab reasoning [--json]      on or off, with what, what it cost, what waits
    collab reasoning resume        go on after a turn went over its cap

A reasoning turn is the one place where this machine's daemon asks a model of its own
accord (`client/turn_runner.py`), so what it does is here to be seen without asking it:
from `turns.json`, the stop beside it, `worker.log`, and the hub's ledger if the hub
answers. STATUS, FIGURES, KINDS AND CODES – never a reason or a text, which are not
kept either.

RESUMING IS AGREEING TO PAY AGAIN on an assumption that has just proved wrong: the allowance
for the CLI's own prompt. So the figures of that turn are shown and a one-time code is typed
back at a terminal (`consent.request`), and only the stop whose figures were shown is lifted.

WHAT THE CODE IS AND IS NOT. It keeps an agent from going on by accident, or because a peer's
message suggested it: an agent's own process, a script, a pipe and a tmux pane are refused. It
does NOT stop a program running as you that sets out to: one that detached itself and opened a
terminal of its own read the code and was accepted (review R13-1), and the stop is a file of
yours. What it guards is money within the session's reasoning turns an hour, no more, so it is
not made stronger than that.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Mapping

#: Turns shown, the newest last; and how much of the log's end is read for them.
SHOWN = 10
LOG_TAIL = 512 * 1024


def add_parser(sub: Any, add_session_flag: Any, func: Any) -> None:
    """The `collab reasoning` parser; cli.py calls this with its own helpers."""
    p = sub.add_parser("reasoning", help="what this machine's reasoning turns are doing, what they cost, and whether"
                                         " they are stopped")
    p.add_argument("action", nargs="?", choices=("resume",),
                   help="go on after a turn went over its input cap: asks at your own terminal, with its figures")
    p.add_argument("--json", action="store_true", help="print it as JSON")
    add_session_flag(p)
    p.set_defaults(func=func)


def _json_file(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as fh:
            found = json.loads(fh.read(1024 * 1024))
    except (OSError, ValueError, RecursionError):
        return {}
    return found if isinstance(found, dict) else {}


def _word(value: Any, limit: int = 80) -> str:
    from .protocol import scrub
    return " ".join(scrub(str(value)).split())[:limit]


def _turns(root: Path) -> list[dict[str, Any]]:
    """The `reasoning` lines at the end of worker.log, each field by name: a line is
    written by us and the file is anybody's to edit."""
    lines: list[bytes] = []
    for name in ("worker.log.1", "worker.log"):
        try:
            with (root / name).open("rb") as fh:
                size = fh.seek(0, 2)
                fh.seek(max(0, size - LOG_TAIL))
                read = fh.read(LOG_TAIL).splitlines()
        except OSError:
            continue
        lines += read[1:] if size > LOG_TAIL else read      # the first may be half a line
    found = []
    for raw in lines:
        if b'"reasoning"' not in raw:
            continue
        try:
            line = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        if not isinstance(line, dict) or line.get("event") != "reasoning":
            continue
        actions = line.get("actions") if isinstance(line.get("actions"), list) else []
        found.append({k: _word(line[k]) for k in ("ts", "did", "status", "code") if isinstance(line.get(k), str)}
                     | {k: line[k] for k in ("findings", "seconds", "input", "output") if type(line.get(k)) in (int, float)}
                     | {"actions": [{k: _word(a.get(k, "")) for k in ("kind", "code")} for a in actions if isinstance(a, dict)]})
    return found[-SHOWN:]


def _findings(rows: Any) -> list[dict[str, Any]]:
    return [{"subject": _word(r[0]), "condition": _word(r[1]), "evidence_revision": r[2],
             **({"since": r[3]} if len(r) > 3 and type(r[3]) in (int, float) else {})}
            for r in rows if isinstance(r, list) and len(r) >= 3 and type(r[2]) is int] if isinstance(rows, list) else []


def gather(profile: Any, hub: Any) -> dict[str, Any]:
    """All of it, as `--json` prints it. `hub()` gives a client as a context."""
    from .client import debate_summary, paid_turn, turn_runner
    from .client.cli_reasoner import CliReasoner, no_room
    from .client.hub_client import HubError
    from .client.machine_budget import FILE as HOUR, Hour
    root, chosen = Path(profile.dir), paid_turn.settings()
    reasoner = CliReasoner(root, chosen.model)
    agent, why = reasoner.cli(look=True)
    record = _json_file(root / turn_runner.FILE)
    current = record.get("current") if isinstance(record.get("current"), dict) else None
    try:
        with hub() as client:
            budget: dict[str, Any] = {"available": True, **client.budget(chosen.account)}
    except HubError as exc:
        budget = {"available": False, "error": _word(exc, 200)}
    hour = Hour(paid_turn.lock_path().with_name(HOUR), (chosen.hour_input, chosen.hour_output))
    kinds, spent = ("input_tokens", "output_tokens"), hour.used(time.time(), look=True)
    return {"on": chosen.on, "cli": agent, "cli_missing": why, "no_room": no_room(agent, chosen.input_tokens), "model": _word(reasoner.model_for(agent)) if agent else "",
            "input_tokens": chosen.input_tokens, "output_tokens": chosen.output_tokens,
            "machine": {"limits": dict(zip(kinds, hour.most)), "used": None if spent is None else dict(zip(kinds, spent))},
            "stopped": paid_turn.stopped(root), "turn": _word(current.get("state", "")) if current else "",
            "waiting": _findings(record.get("waiting")), "told": _findings(record.get("told")), "turns": _turns(root),
            "set_aside": [{**r, "said": _word(r["said"], 500)} for r in debate_summary.asides(_json_file(root / debate_summary.FILE))][-SHOWN:],
            "budget": budget}


def _when(at: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(at)) if type(at) in (int, float) else "at a time unknown"
    except (OverflowError, OSError, ValueError):
        return "at a time unknown"


def _over(stop: Mapping[str, Any]) -> str:
    def figure(key: str) -> str:
        return str(stop[key]) if type(stop.get(key)) is int else "unknown"
    return f"a turn took {figure('input')} input tokens and its cap was {figure('cap')} ({_when(stop.get('at'))})"


def _print(found: dict[str, Any], c: Any) -> None:
    now = time.time()
    using = f"{found['cli']}, model {found['model'] or 'not set'}" if found["cli"] else found["cli_missing"]
    if found["on"]:
        print(f"reasoning turns: on  ·  {using}")
    else:
        print(f"reasoning turns: off  ·  they would use: {using}")
        print(c.dim("  `collab config orchestration_reasoner cli` lets this machine's listener ask a model about a stalled goal"))
    print(c.dim(f"  at most {found['input_tokens']} tokens in and {found['output_tokens']} out a turn"))
    if found["no_room"]:
        c.warn(f"{found['no_room']}. Nothing is asked and nothing is spent")
    if found["stopped"] is not None:
        c.warn(f"STOPPED: {_over(found['stopped'])}. No turn runs until you say so: `collab reasoning resume`")
    if found["turn"]:
        print(f"now: a turn is {found['turn']}")
    most, spent = found["machine"]["limits"], found["machine"]["used"]
    print("used this hour by this machine: " + ("its record cannot be read, and counts as an hour used up" if spent is None else
          ", ".join(f"{spent[k]} of {most[k]} {k.replace('_', ' ')}" for k in most)) + c.dim("  (no session's policy raises it)"))
    budget = found["budget"]
    if budget["available"]:
        limits = budget.get("limits") if isinstance(budget.get("limits"), dict) else {}
        for whose, key in (("this account", "account"), ("this participant", "participant")):
            used = budget.get(key) if isinstance(budget.get(key), dict) else {}
            print(f"used this hour by {whose}: " + ", ".join(
                f"{used.get(k, '?')} of {limits.get(k, '?')} {k.replace('_', ' ')}" for k in ("turns", "input_tokens", "output_tokens"))
                + (f" ({used['charged_as_reserved']} charged in full, their use unknown)" if used.get("charged_as_reserved") else ""))
    else:
        print(c.dim(f"the budget is not known: {budget['error']}"))
    for title, rows in (("waiting for a turn", found["waiting"]), ("put to a person while the budget was spent", found["told"][-SHOWN:])):
        if rows:
            print(f"{title}:")
        for row in rows:
            since = f"  ·  {max(0, int((now - row['since']) // 60))} min" if "since" in row else ""
            print(f"  {row['subject']}  {row['condition'].replace('_', ' ')}{since}")
    if found["set_aside"]:
        print("set aside by a model that summed up a debate, and not posted; its words, which may be wrong:")
    for row in found["set_aside"]:
        print(f"  {_when(row['at'])}  {_word(row['dispute'])}  \u00ab{row['said']}\u00bb")
    print("last turns:" if found["turns"] else c.dim("no turn is on record"))
    for turn in found["turns"]:
        what = "cut at its limit of output tokens, and lost" if turn.get("status") == "cut" else turn.get("status") or turn.get("code") or turn.get("did", "")
        figures = "" if turn.get("did") not in ("asked", "question", "debate") else f"  {turn.get('input', 'unknown')} in, {turn.get('output', 'unknown')} out"
        did = "; ".join(f"{a['kind']}: {a['code']}" for a in turn["actions"])
        print(f"  {turn.get('ts', '')}  { {'question': 'a question: ', 'debate': 'a debate: '}.get(turn.get('did'), '') }{what}{figures}" + (f"  ·  {did}" if did else ""))


def _resume(profile: Any, as_json: bool, c: Any) -> int:
    from . import consent
    from .client import paid_turn
    root = Path(profile.dir)

    def answer(state: str, detail: str, code: int) -> int:
        if as_json:
            print(json.dumps({"state": state, "detail": detail}))
        else:
            (c.ok if code == 0 else c.fail)(detail)
        return code
    stop = paid_turn.stopped(root)
    if stop is None:
        return answer("not_stopped", "reasoning turns are not stopped; nothing was changed", 0)
    review = {"operation": "go on with reasoning turns, which cost money", "why it stopped": _over(stop),
              "what that means": "the allowance for the CLI's own prompt is too low, and the next turn is sized by the same one; "
                                 "a lower `orchestration_turn_input_tokens` makes it smaller"}
    digest = hashlib.sha256(json.dumps(stop, sort_keys=True).encode()).hexdigest()
    fields = {"subject": "reasoning-resume", "request_id": digest[:32], "digest": digest,
              "binding": str(getattr(profile, "session_id", "") or "none")}
    try:
        consent.consume(root, consent.request(root, review=review, **fields), **fields)
    except (consent.ConsentRefused, OSError) as exc:
        return answer("refused", f"still stopped: {_word(exc, 200)}", 1)
    if not paid_turn.resume(root, stop):
        return answer("changed", "still stopped: the stop changed while you read it; look again with `collab reasoning`", 1)
    return answer("resumed", "reasoning turns go on; the listener sees it at its next look, with no restart", 0)


def run(args: Any, profile: Any) -> int:
    from . import cli as c
    if getattr(args, "action", None) == "resume":
        return _resume(profile, bool(args.json), c)
    found = gather(profile, lambda: c._client(profile))
    if args.json:
        print(json.dumps(found))
    else:
        _print(found, c)
    return 0


__all__ = ["add_parser", "gather", "run"]
