"""What is KNOWN about a goal's delivery and outcome: each fact from its own event (D4.3).

Plan §«Evidence labels»: «Show separate states for hub commit, receiver
persistence, adapter submission, explicit acknowledgement, work started and
verified result. Each needs its own observation. Queue success or stream
output proves submission only. Never infer «read» or «completed» from it.»

So a goal's evidence is six facts, and each is either OBSERVED – an operation
event this reader was shown, naming this goal – or «not reported»:

| fact      | its own event                                   | drawn                                   |
|-----------|-------------------------------------------------|-----------------------------------------|
| committed | `goal.set`/`goal.revise`, outcome `committed`    | committed by hub #seq                   |
| stored    | `goal.ack` stage `stored` (the receiver queued it)| stored by receiver                      |
| submitted | `goal.ack` stage `submitted` (typed into its thread)| submitted to thread th_… (gen N)     |
| progress  | `goal.progress` – started, working, blocked, …   | the latest stage, with its class        |
| reported  | `goal.complete`, outcome `reported`              | reported by X                           |
| result    | `goal.verify`, outcome `verified`/`rejected`     | verified by X / rejected by X           |

NOTHING IS INFERRED. «submitted» is never «read» or «started»; «reported»
is never «verified»; an absent `stored` is «not reported» even when
`submitted` is there. A reader who was not shown an event – the ack and the
progress are the holder's and the issuer's (`audience="target"`) – sees «not
reported», which is the truth about what reached THEM.

Pure: events in, facts out. The dashboard's goal panel reads the events in
this participant's inbox; `collab goal show` can read the operation feed
through `from_feed`. Words in a note are someone else's: only the CLASS of a
`stopped` or `blocked` note is kept (the text before its first colon, when it
is a known word), never the note.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Iterable

#: Progress stages, in the order a goal moves through them; the latest seen wins.
STAGES = ("started", "working", "blocked", "stopped", "finished_anyway", "uncertain")

#: The note classes a `stopped`/`blocked` report may lead with – anything else is
#: the reporter's own words and is not drawn.
NOTE_CLASSES = ("stale_target", "unsupported", "paused", "policy_unreadable", "uncertain",
                "cancelled", "refused")

#: The reason of the release by which a daemon offers a goal that its agent cannot be given (S2.4): the plan's own label.
#: The hub takes a release with exactly these words for such an offer, and tells whoever gave the goal.
OFFERED = "exact thread unsupported · awaiting claim"

#: HOW A GOAL WAS GIVEN, one fixed word in its `goal.ack` `submitted`: "native", or why it was typed as a line.
#: Whoever set it is the one who wonders. A goal of a peer's is only ever `peer`: what else is so on that machine
#: is not theirs to learn (`native_goal.way` asks that first).
GIVEN = {
    "native": "given as the agent's own /goal",
    "peer": "it is not from that agent's own user",
    "passed_on": "it began as somebody else's request",
    "switched_off": "`goal_delivery` is typed there",
    "other_program": "the agent's pane is not known to be Claude Code's",
    "no_status_line": "Collab's status line does not say there which session it is (`collab statusline install`)",
    "record": "the session's record could not be read",
    "too_long": "it is too long for a command",
    "busy": "the agent was at work for 15 minutes",
    "own_goal": "the agent had a goal its person set, for 15 minutes",
    "asking": "the agent showed a question for 15 minutes",
    "draft": "something was written in the agent's prompt for 15 minutes",
    "changed": "it changes a goal the agent had already, and could not be set at that moment",
    "unknown_prompt": "the agent's prompt is not one known to be ready",
    "fault": "it could not be told how",
}


def given(word: Any) -> str:
    """The words for it; "" for none, or one this build does not know."""
    said = GIVEN.get(word) if isinstance(word, str) else None
    return "" if said is None else said if word == "native" else f"typed as a line: {said}"


#: The most operation-feed pages `from_feed` reads for one goal.
FEED_PAGES = 20

#: The whole read, across its pages. Each page has its own 15 s bound in the
#: client; a hub answering every page slowly while moving its cursor one row at
#: a time held `collab goal show` for 20 × 15 s (A6). Past this, what was read
#: is used and the line says the evidence is incomplete.
FEED_SECONDS = 15.0

FACTS = ("committed", "stored", "submitted", "progress", "reported", "result")


def _as_dict(env: Any) -> dict[str, Any]:
    if isinstance(env, dict):
        return env
    to_dict = getattr(env, "to_dict", None)
    return to_dict() if callable(to_dict) else {}


def _when(ts: Any) -> float | None:
    if isinstance(ts, (int, float)):
        return float(ts)
    if isinstance(ts, str):
        try:
            return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def facts(events: Iterable[Any], goal_id: str, revision: int | None = None) -> dict[str, Any]:
    """The six facts about `goal_id` (at `revision`, when given) from these events.

    A fact is a dict (`seq`, `at`, `by` and its own fields) or None when no
    event observed it. Later events of the same fact replace earlier ones.
    """
    found: dict[str, Any] = {name: None for name in FACTS}
    target: dict[str, Any] = {}
    for raw in events:
        env = _as_dict(raw)
        if env.get("kind") != "op":
            continue
        body = env.get("body") if isinstance(env.get("body"), dict) else {}
        op = body.get("op") if isinstance(body.get("op"), dict) else {}
        inner = op.get("body") if isinstance(op.get("body"), dict) else {}
        outcome = body.get("outcome") if isinstance(body.get("outcome"), dict) else {}
        named = inner.get("goal_id") or outcome.get("goal_id")
        if named != goal_id:
            continue
        rev = inner.get("revision") or outcome.get("revision")
        if revision is not None and type(rev) is int and rev != revision:
            continue
        seen = {"seq": env.get("seq"), "at": _when(env.get("ts")), "by": str(env.get("from") or "")}
        kind, result = op.get("kind"), outcome.get("result")
        if kind in ("goal.set", "goal.revise") and result == "committed":
            found["committed"] = seen
            if isinstance(op.get("target"), dict):
                target = op["target"]
        elif kind == "goal.ack" and inner.get("stage") in ("stored", "submitted"):
            found[inner["stage"]] = {**seen, **({"given": inner["given"]} if given(inner.get("given")) else {})}
        elif kind == "goal.progress" and inner.get("stage") in STAGES and result != "late_evidence":
            note = str(inner.get("note") or "")
            head = note.split(":", 1)[0].strip()
            found["progress"] = {**seen, "stage": inner["stage"],
                                 "class": head if head in NOTE_CLASSES else ""}
        elif kind == "goal.complete" and result == "reported":
            found["reported"] = seen
        elif kind == "goal.verify" and result in ("verified", "rejected"):
            found["result"] = {**seen, "result": result, **({"same_machine": True} if outcome.get("same_machine") is True else {})}
    if found["submitted"] is not None and target.get("thread"):
        found["submitted"] = {**found["submitted"], "thread": str(target["thread"]),
                              "generation": target.get("generation")}
    return found


def _clean(text: Any, limit: int = 40) -> str:
    """Hub text as a terminal may print it (A5): the one cleaning rule, then cut."""
    from .protocol import scrub
    return " ".join(scrub(str(text or "")).split())[:limit]


def _clock(fact: dict[str, Any]) -> str:
    at = fact.get("at")
    return time.strftime(" %H:%M", time.localtime(at)) if isinstance(at, (int, float)) else ""


def lines(found: dict[str, Any]) -> list[str]:
    """One short line per fact, in order; «not reported» for what nobody observed."""
    out = []
    fact = found.get("committed")
    seq = fact.get("seq") if fact else None
    out.append((f"committed by hub #{seq if type(seq) is int else '?'}{_clock(fact)}") if fact
               else "committed: not reported")
    fact = found.get("stored")
    out.append(f"stored by receiver{_clock(fact)}" if fact else "stored by receiver: not reported")
    fact = found.get("submitted")
    if fact:
        where = (f" {_clean(fact['thread'], 28)}" + (f" (gen {fact['generation']})"
                                              if type(fact.get("generation")) is int else "")
                 if fact.get("thread") else "")
        out.append(f"submitted to thread{where}{_clock(fact)}")
        if how := given(fact.get("given")):
            out.append(how)
    else:
        out.append("submitted to thread: not reported")
    fact = found.get("progress")
    if fact:
        cls = f" ({fact['class']})" if fact.get("class") else ""
        out.append(f"{fact['stage']}{cls} by {_clean(fact['by']) or 'the holder'}{_clock(fact)}")
    else:
        out.append("started: not reported")
    fact = found.get("reported")
    out.append(f"reported by {_clean(fact['by']) or 'the holder'}{_clock(fact)}" if fact else "reported: not yet")
    fact = found.get("result")
    from .parties import LABEL
    out.append(f"{fact['result']} by {_clean(fact['by']) or 'someone'}" + (f" ({LABEL})" if fact.get("same_machine") else "")
               + _clock(fact) if fact else "result: not yet")
    if found.get("incomplete"):
        out.append("evidence incomplete: the hub's feed did not finish in time")
    return out


def from_feed(hub: Any, goal_id: str, revision: int | None = None) -> dict[str, Any]:
    """`facts` from the operation feed this reader may read (`hub.ops_feed`), bounded
    at FEED_PAGES pages. For `collab goal show`; the dashboard uses its inbox."""
    import time as clock
    events, after, until, incomplete = [], 0, clock.monotonic() + FEED_SECONDS, False
    for _ in range(FEED_PAGES):
        if clock.monotonic() > until:
            incomplete = True
            break
        page = hub.ops_feed(after)
        if not isinstance(page, dict):
            incomplete = True
            break
        for item in page.get("operations") or []:
            if isinstance(item, dict) and isinstance(item.get("event"), dict):
                event = dict(item["event"])
                if isinstance(item.get("outcome"), dict):
                    body = dict(event.get("body") or {})
                    body.setdefault("outcome", item["outcome"])
                    event["body"] = body
                events.append(event)
        cursor, top = page.get("cursor"), page.get("committed_seq")
        if type(cursor) is not int or type(top) is not int or cursor <= after or cursor >= top:
            break
        after = cursor
    else:
        incomplete = True          # FEED_PAGES read and the feed still not at its end
    return {**facts(events, goal_id, revision), "incomplete": incomplete}
