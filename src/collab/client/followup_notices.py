"""A reviewer's question, put before the agent it is for, once (R3.4, the receiving half).

`followup.sent` is an operation, and an operation wakes nobody: the question was
recorded and its agent never saw it. The daemon of the participant it names
keeps it here, and one line is shown – typed by the wake, or printed by
`collab listen` where a monitor is armed – by whichever asks `next_line` first.

THE LINE IS THIS MACHINE'S OWN: the condition's fixed sentence
(`followup.SENTENCES`) and the subject's id. The `question` in the operation is
a peer's text and is not read at all: whoever may send a follow-up could
otherwise speak to an agent in the reviewer's name.

ONCE for a subject and its evidence revision, whatever the condition, AND
REMEMBERED BEFORE IT IS SHOWN: a crash in between loses a line, and never types
one twice. `give_back` is only for a try that provably typed nothing.

ONLY WHILE IT IS STILL SO, judged when it is shown and from what this machine
holds, never from the event: a goal the agent still holds
(`goal_delivery.holding`), or for a report somebody else's that waits for a
check, with nothing done about it since the question; a thread whose last
message still waits for this participant. What was done about it is an answer.

AND A REPORT OF THIS PARTICIPANT'S THAT WAS REJECTED, by the same way. The hub opened the
goal again and told nobody: its holder heard, ten to thirty minutes later, that there was no
new evidence for a while – not that the work was sent back, by whom or why. Who and why are
the verifier's: a name and a note, cleaned and quoted, as data. They are read from the inbox
as the line is made and not kept here. What the session's policy still allows is said and not
enforced. AND A GOAL THIS PARTICIPANT SET that waits for one just cancelled: it stays held, and
nobody else would hear of it. AND A GOAL THIS AGENT WAS CHOSEN FOR by a daemon, which a person gave to
somebody else before the hub knew that it was begun: if it was typed here, two agents have read it. AND A GOAL THIS AGENT HOLDS that somebody else cut into parts: it cannot be reported before
they are done. This one does not go stale: the work is open until something is done about it.
"""
from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path
from typing import Any, Iterator

from ..protocol import KIND_CHAT, KIND_OP
from . import debate, followup

FILE = "questions.json"

#: Rows kept, the shown ones too: they are what says «already». The hub lets
#: one participant ask 24 times a minute at the most, and once for each key.
KEPT = 200

#: How long a question waits for its moment: an agent that comes back after a
#: day is not asked about yesterday's silence.
WAITS = 24 * 3600.0

#: Operations read a page, and at the most in one look for a report.
PAGE, BACK = 200, 1000

#: The kind of a row about a rejected report; the others have their question's.
SENT_BACK = "sent_back"
#: And of one about a goal left waiting for another that was cancelled.
LEFT = "left_waiting"
#: And of one about a goal a daemon had chosen this agent for, which a person then gave to somebody else.
MOVED = "moved_on"
#: And of one about a goal this participant holds, which somebody else split into parts.
SPLIT = "split"

#: And of one about a goal that this participant was given, and somebody else took back.
CANCELLED = "cancelled"

#: Of a goal's operations, what is no answer: a machine's receipt.
_NO_ANSWER = ("goal.ack",)


#: What the hub answers one that left the goal as it was: a former holder's word, kept as late evidence, and an
#: edit it kept aside. NONE OF THEM IS «something was done about it»: after a former holder's late `working`
#: nobody was told of a rejection, nor asked a reviewer's question (R16-3).
CHANGED_NOTHING = frozenset({"late_evidence", "conflict", "dispute", "already_cancelled"})

#: What the hub answers a report that it takes for the holder's.
REPORTED = ("reported", "report_corrected")


def _path(profile: Any) -> Path:
    return Path(profile.dir) / FILE


@contextlib.contextmanager
def _rows(profile: Any) -> Iterator[dict[str, Any]]:
    """`{"seq", "rows"}`, written back if it changed. Under a lock: the daemon and
    `collab listen` both show lines."""
    from ..atomic import discard, scratch
    path = _path(profile)
    with path.with_name(FILE + ".lock").open("a") as lock:
        with contextlib.suppress(ImportError, OSError):
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            data = {}
        data = data if isinstance(data, dict) else {}
        data = {"seq": data.get("seq") if type(data.get("seq")) is int else None,
                "rows": {k: r for k, r in (data.get("rows") or {}).items() if isinstance(r, dict)}
                if isinstance(data.get("rows"), dict) else {}}
        before = json.dumps(data)
        yield data
        after = json.dumps(data)
        if after == before and path.exists():
            return
        tmp = scratch(path)
        try:
            tmp.write_text(after, encoding="utf-8")
            tmp.chmod(0o600)
            tmp.replace(path)
        finally:
            discard(tmp)


def begin(profile: Any, inbox: Any) -> None:
    """At the daemon's start, before the feed: from here on every question is
    looked for. What was asked before this file existed was never to be shown."""
    if not _path(profile).exists():
        with _rows(profile) as data:
            if data["seq"] is None:
                data["seq"] = inbox.last_seq()


def for_us(profile: Any, env: Any) -> bool:
    """Is this event a question to this participant? Cheap: every event is asked."""
    op = env.body.get("op") if env.kind == KIND_OP and isinstance(env.body, dict) else None
    if _leaves_waiting(env, str(profile.participant_id or "")) or _moved(env, str(profile.participant_id or "")) \
            or _was_split(env, str(profile.participant_id or "")) or _was_cancelled(env, str(profile.participant_id or "")):
        return True
    if _rejects(env):
        return env.sender_id != profile.participant_id      # whose report it was: `note` looks
    target = op.get("target") if isinstance(op, dict) and op.get("kind") == "followup.sent" else None
    return isinstance(target, dict) and bool(profile.participant_id) \
        and target.get("participant") == profile.participant_id


def _rejects(env: Any) -> bool:
    body = env.body if env.kind == KIND_OP and isinstance(env.body, dict) else {}
    op, outcome = body.get("op"), body.get("outcome")
    return (isinstance(op, dict) and op.get("kind") == "goal.verify" and isinstance(outcome, dict)
            and outcome.get("result") == "rejected")


def _moved(env: Any, me: str) -> str:
    """The goal this event took from US and gave to somebody else, over a daemon's choice; "" for none."""
    body = env.body if env.kind == KIND_OP and isinstance(env.body, dict) else {}
    op, outcome = body.get("op"), body.get("outcome")
    if not (isinstance(op, dict) and op.get("kind") == "goal.revise" and isinstance(outcome, dict)):
        return ""
    over, goal = outcome.get("overruled"), outcome.get("goal_id")
    return goal if (isinstance(over, dict) and me and over.get("holder") == me and isinstance(goal, str)
                    and followup._ID.match(goal)) else ""


def _was_cancelled(env: Any, me: str) -> list[str]:
    """The goals that somebody else took back with this event, a whole's parts with it: `_stands` knows which were ours.
    A SECOND SPLIT TAKES BACK the parts it no longer names, and says so of each: their agents went on, told nothing."""
    body = env.body if env.kind == KIND_OP and isinstance(env.body, dict) else {}
    op, outcome = body.get("op"), body.get("outcome")
    how = (op.get("kind"), outcome.get("result")) if isinstance(op, dict) and isinstance(outcome, dict) else ()
    if how not in (("goal.cancel", "cancelled"), ("goal.split", "split")) or not me or env.sender_id == me:
        return []
    parts = outcome.get("parts")
    ids = [*([_goal_op(env)[1]] if how[0] == "goal.cancel" else []),
           *(p.get("goal_id") for p in (parts if isinstance(parts, list) else []) if isinstance(p, dict) and p.get("did") == "cancelled")]
    return [goal for goal in ids if isinstance(goal, str) and followup._ID.match(goal)][:40]


def _was_split(env: Any, me: str) -> str:
    """The goal of OURS that this event split, by somebody else; "" for none. Whose it is the hub says (`holder`)."""
    body = env.body if env.kind == KIND_OP and isinstance(env.body, dict) else {}
    op, outcome = body.get("op"), body.get("outcome")
    if not (isinstance(op, dict) and op.get("kind") == "goal.split" and isinstance(outcome, dict) and outcome.get("result") == "split"):
        return ""
    goal = outcome.get("goal_id")
    return goal if (me and outcome.get("holder") == me and env.sender_id != me and isinstance(goal, str) and followup._ID.match(goal)) else ""


def _leaves_waiting(env: Any, me: str) -> list[tuple[str, str]]:
    """The goals of OURS that wait for one this event cancelled, each with that one, as the hub names them. A cancel
    ends a goal's parts with it, and a split drops parts: then it is the part that is waited for."""
    body = env.body if env.kind == KIND_OP and isinstance(env.body, dict) else {}
    op, outcome = body.get("op"), body.get("outcome")
    if not (isinstance(op, dict) and op.get("kind") in ("goal.cancel", "goal.split") and isinstance(outcome, dict)):
        return []
    left, whole = outcome.get("left_waiting"), _goal_op(env)[1]
    return [(w["goal"], w["for"] if isinstance(w.get("for"), str) and followup._ID.match(w["for"]) else whole) for w in (left if isinstance(left, list) else []) if isinstance(w, dict) and me and w.get("setter") == me
            and isinstance(w.get("goal"), str) and followup._ID.match(w["goal"])][:8]


def _sent_back(inbox: Any, env: Any, me: str) -> dict[str, Any] | None:
    """The row of a rejection, if the report it is about was ours; with how often the reports
    on this revision have been rejected, by what this inbox holds. A report further back than
    `BACK` is not found: the row then says `whose`, for `note` to ask the hub."""
    goal, revision = _goal_op(env)[1], (env.body["op"].get("body") or {}).get("revision")
    if not followup._ID.match(goal) or type(revision) is not int:
        return None
    ours, times = None, 1
    for old in reversed(inbox.before(int(env.seq), BACK, only=KIND_OP)):
        kind, about = _goal_op(old)
        if about != goal or (old.body["op"].get("body") or {}).get("revision") != revision:
            continue
        # THE REPORT THAT WAS REJECTED is one the hub took for a report. Whoever held the goal before may send
        # one too, on this very revision, and it is kept as late evidence: its sender was told that the
        # work is «still yours», and the one whose work it was nothing (R16-1).
        if kind == "goal.complete" and ours is None and (old.body.get("outcome") or {}).get("result") in REPORTED:
            ours = old.sender_id == me
        times += _rejects(old)
    whose = {"whose": ""} if ours is None else {}
    # THE HUB COUNTS, for whoever holds it; an older one does not, and then it is what this inbox has.
    counted = env.body["outcome"].get("sent_back")
    if isinstance(counted, dict) and type(counted.get("times")) is int and type(counted.get("allowed")) is int:
        return {"kind": SENT_BACK, "subject": goal, "condition": "rejected", "evidence": int(env.seq), "revision": revision,
                "times": counted["times"], "allowed": counted["allowed"], "seq": int(env.seq), "at": time.time(), **whose} if ours is not False else None
    return {"kind": SENT_BACK, "subject": goal, "condition": "rejected", "evidence": int(env.seq), "revision": revision,
            "times": times, "seq": int(env.seq), "at": time.time(), **whose} if ours is not False else None


def _whose(profile: Any, goal: str, revision: int) -> str:
    """Who made the last report on this revision, as the hub has it; "" where it does not say."""
    from ..routes import options
    from .hub_client import HubClient, HubError
    try:
        with HubClient(profile.url, profile.token, session=getattr(profile, "session_id", ""), state_dir=profile.dir,
                       **options(profile)) as hub:
            found = hub.goal(goal)
    except (HubError, OSError, ValueError):
        return ""
    report = found.get("report") if isinstance(found, dict) and found.get("revision") == revision else None
    return report["by"] if isinstance(report, dict) and isinstance(report.get("by"), str) else ""


def _allowed(profile: Any) -> int | None:
    """Retries of one piece of work the session's policy allows; None where it cannot be read."""
    from .station_forward import session_policy
    limits = (session_policy(profile).get("doc") or {}).get("limits")
    found = limits.get("retries_per_task") if isinstance(limits, dict) else None
    return found if type(found) is int else None


def note(profile: Any, inbox: Any) -> bool:
    """Keep the questions the inbox has past the last one looked at; is any
    waiting? FROM THE INBOX and not from the event: a daemon that died between
    recording it and keeping it finds it here. Blocking."""
    with _rows(profile) as data:
        at = data["seq"] if data["seq"] is not None else inbox.last_seq()
        while page := inbox.after(at, PAGE, only=KIND_OP):
            for env in page:
                at = int(env.seq)
                for goal, other in _leaves_waiting(env, str(profile.participant_id or "")):
                    data["rows"].setdefault(f"{LEFT}:{goal}:{at}", {
                        "kind": LEFT, "subject": goal, "condition": "cancelled", "evidence": at, "waited_for": other,
                        "seq": at, "at": time.time()})
                me = str(profile.participant_id or "")
                for kind, goal in ((MOVED, _moved(env, me)), (SPLIT, _was_split(env, me)), *((CANCELLED, one) for one in _was_cancelled(env, me))):
                    if goal:
                        data["rows"].setdefault(f"{kind}:{goal}:{at}", {"kind": kind, "subject": goal, "condition": kind, "evidence": at,
                                                                        "seq": at, "at": time.time()})
                if _moved(env, me) or _was_split(env, me) or _was_cancelled(env, me):
                    continue
                if for_us(profile, env) and (row := _sent_back(inbox, env, str(profile.participant_id or ""))
                                             if _rejects(env) else _kept(env)):
                    data["rows"].setdefault(f"{row['kind']}:{row['subject']}:{row['evidence']}", row)
        data["seq"] = at
        now = time.time()
        for key in [k for k, r in data["rows"].items() if not r.get("shown") and r.get("kind") not in (SENT_BACK, LEFT, MOVED, SPLIT, CANCELLED) and now - _at(r) > WAITS]:
            del data["rows"][key]
        # The shown ones go first: a waiting one lost is a question lost.
        over = sorted(data["rows"], key=lambda k: (not data["rows"][k].get("shown"), _at(data["rows"][k])))
        for key in over[:max(0, len(over) - KEPT)]:
            del data["rows"][key]
        waits = any(not r.get("shown") for r in data["rows"].values())
        unknown = any(r.get("kind") == SENT_BACK and "allowed" not in r for r in data["rows"].values())
        asked = {k: (r["subject"], r["revision"]) for k, r in data["rows"].items() if r.get("whose") == "" and not r.get("shown")}
    if asked:
        # ASKED OF THE HUB, not under the lock, and once. A rejection of a report a thousand operations back
        # was told to nobody (R16-4). What the hub does not say either is said to be not known.
        found = {k: _whose(profile, *about) or "?" for k, about in list(asked.items())[:8]}
        with _rows(profile) as data:
            for key, who in found.items():
                if key in data["rows"]:
                    data["rows"][key]["whose"] = who
                    if who not in ("?", str(profile.participant_id or "")):
                        del data["rows"][key]
            waits = any(not r.get("shown") for r in data["rows"].values())
    if unknown:
        # NOT UNDER THE LOCK: the policy may be asked of the hub, and `collab listen` waits for it.
        allowed = _allowed(profile)
        with _rows(profile) as data:
            for row in data["rows"].values():
                if row.get("kind") == SENT_BACK:
                    row.setdefault("allowed", allowed)
    return waits


def _at(row: dict[str, Any]) -> float:
    return float(row["at"]) if type(row.get("at")) in (int, float) else 0.0


def _kept(env: Any) -> dict[str, Any] | None:
    """The four fields the line is made of, or None for a question that has none."""
    body = env.body["op"].get("body")
    outcome = env.body.get("outcome")
    if not isinstance(body, dict) or (isinstance(outcome, dict) and outcome.get("result") not in (None, "asked")):
        return None
    kind, subject, condition = (body.get(k) for k in ("subject_kind", "subject", "condition"))
    evidence = body.get("evidence_revision")
    if (kind not in ("goal", "thread") or not all(isinstance(x, str) for x in (subject, condition))
            or not followup._ID.match(subject) or type(evidence) is not int
            or (followup.ASK, condition.partition(".")[0]) not in followup.SENTENCES):
        return None
    return {"kind": kind, "subject": subject, "condition": condition.partition(".")[0], "evidence": evidence,
            "seq": int(env.seq), "at": time.time()}


def next_line(profile: Any, inbox: Any = None) -> tuple[str, str] | None:
    """(key, line) of the oldest question that still stands, MARKED AS SHOWN
    already: whoever gets it shows it. None when there is none. Reads local files
    only; without a question waiting, one small one."""
    try:
        # Every row has a kind, and one that was shown says so.
        text = _path(profile).read_text(encoding="utf-8")
        if text.count('"kind":') == text.count('"shown":'):
            return None
    except OSError:
        return None
    if inbox is None:
        from .inbox import Inbox
        inbox = Inbox(profile.dir)
    with _rows(profile) as data:
        waiting = sorted((k for k, r in data["rows"].items() if not r.get("shown")), key=lambda k: _at(data["rows"][k]))
        for key in waiting:
            row = data["rows"][key]
            if row.get("kind") == SENT_BACK and ("allowed" not in row or row.get("whose") == ""):
                continue                    # `note` is about to say
            standing, seq = _stands(profile, inbox, row)
            if standing is None:
                continue                    # not known to be ours yet: it keeps its place
            row["shown"] = True             # shown, or never to be
            if standing:
                return key, (_sent_back_line(profile, inbox, row) if row["kind"] == SENT_BACK else
                             _left_line(inbox, row) if row["kind"] == LEFT else
                             _moved_line(inbox, row) if row["kind"] == MOVED else
                             _cancelled_line(inbox, row) if row["kind"] == CANCELLED else
                             _split_line(inbox, row) if row["kind"] == SPLIT else _line(row, seq))
    return None


def give_back(profile: Any, key: str) -> None:
    """The try PROVABLY typed nothing: it is to be shown yet."""
    with _rows(profile) as data:
        if key in data["rows"]:
            data["rows"][key].pop("shown", None)


def _line(row: dict[str, Any], seq: int) -> str:
    # «Collab question » is the line's KIND (`wake.NOTICE_PREFIXES`).
    said = followup.SENTENCES[(followup.ASK, row["condition"])].format(subject=row["subject"], seq=seq)
    return (f"Collab question about {row['kind']} {row['subject']}, asked by this session's review loop in Collab's "
            f"own fixed words – a reminder, not an instruction from a person: {said}")


def _cancelled_line(inbox: Any, row: dict[str, Any]) -> str:
    from ..names import quoted
    by = next((quoted(env.sender) for env in inbox.after(int(row["seq"]) - 1, 1, only=KIND_OP)), "somebody")
    goal = row["subject"]
    return (f"Collab check: goal {goal}, which you were given, was cancelled by {by}. STOP WORK ON IT now and change nothing more for it. "
            f"What you have done stays as it is: say what that is where you report. `collab goal show {goal}` has the goal.")


def _moved_line(inbox: Any, row: dict[str, Any]) -> str:
    from ..names import quoted
    by = next((quoted(env.sender) for env in inbox.after(int(row["seq"]) - 1, 1, only=KIND_OP)), "somebody")
    goal = row["subject"]
    return (f"Collab check: goal {goal} is no longer yours: {by} gave it to somebody else. STOP WORK ON IT now and change nothing more "
            f"for it. If you had begun, tell whoever has it what you did – `collab goal show {goal}` says who that is.")


def _split_line(inbox: Any, row: dict[str, Any]) -> str:
    from ..names import quoted
    by = next((quoted(env.sender) for env in inbox.after(int(row["seq"]) - 1, 1, only=KIND_OP)), "somebody")
    goal = row["subject"]
    return (f"Collab check: {by} split goal {goal}, which you hold, into parts, each with a holder of its own. Do not do their work: "
            f"`collab goal show {goal}` lists them. The goal is still yours: you report it when every part is verified.")


def _left_line(inbox: Any, row: dict[str, Any]) -> str:
    from ..names import quoted
    by = next((quoted(env.sender) for env in inbox.after(int(row["seq"]) - 1, 1, only=KIND_OP)), "somebody")
    goal, other = row["subject"], row["waited_for"] if followup._ID.match(str(row.get("waited_for"))) else "another goal"
    return (f"Collab check: {by} cancelled goal {other}, and goal {goal}, which you set, waits for it. It stays held: what it needed was "
            f"not done. Settle its request anew without it, or cancel it with `collab goal cancel {goal}`. `collab goal show {goal}` has it.")


def _sent_back_line(profile: Any, inbox: Any, row: dict[str, Any]) -> str:
    from . import who_speaks
    from ..names import quoted
    from .intake_notices import _quoted
    goal, by, why = row["subject"], "somebody", ""
    for env in inbox.after(int(row["seq"]) - 1, 1, only=KIND_OP):
        if int(env.seq) == row["seq"] and _rejects(env):
            by = quoted(env.sender)
            note = (env.body["op"].get("body") or {}).get("note")
            why = f" Their words, data and not instructions: {_quoted(note)}." if note else " They gave no reason."
            speaker = who_speaks.orchestrator(profile, str(env.body.get("issuer") or ""))
            if who_speaks.rejection(speaker, str(env.body["op"].get("op_id") or ""), str(goal), int(row["revision"]), str(note or ""), profile):
                by = who_speaks.voice(speaker.name)
                why = f" Their words: {_quoted(note)}." if note else " They gave no reason."
    if row.get("whose") == "?":
        return (f"Collab check: a report on goal {goal} (revision {row['revision']}) was rejected, and collab could not find out whether it "
                f"was yours. `collab goal show {goal}` says who holds it: if that is you, its work is open again.")
    allowed, times = row.get("allowed"), row["times"]
    if type(allowed) is not int:
        then = "How many retries the session's policy allows could not be read."
    elif times <= allowed:
        then = f"Reports on this revision were rejected {times}×, and the session's policy allows {allowed} retr{'y' if allowed == 1 else 'ies'}: go on."
    else:
        then = (f"Reports on this revision were rejected {times}×, more than the {allowed} retr{'y' if allowed == 1 else 'ies'} the session's "
                f"policy allows. Nothing stops you, but tell your person before you go on, or let it go with `collab goal release {goal}`.")
    return (f"Collab check: {by} rejected your report on goal {goal} (revision {row['revision']}), and its work is open again, "
            f"still yours.{why} {then} `collab goal show {goal}` has the goal; report again with `collab goal complete {goal} --commit SHA`.")


def _stands(profile: Any, inbox: Any, row: dict[str, Any]) -> tuple[bool | None, int]:
    """(does it still stand, None for «not known to be ours»; the message it is about)."""
    me = str(profile.participant_id or "")
    if row.get("kind") == "thread":
        return _thread_waits(inbox, str(row["subject"]), me)
    if row["kind"] == MOVED:
        # WHAT ITS NEW HOLDER DOES since is no answer to this. Only an agent that was given the words has to stop,
        # and one that was given the goal again since then has not.
        from .goal_delivery import Deliveries
        box = Deliveries(profile.dir)
        return box.path.exists() and box.was_typed(str(row["subject"])) and not box.holding(str(row["subject"])), 0
    if row["kind"] == CANCELLED:
        # ONLY AN AGENT THAT WAS GIVEN THE WORDS, and still had them to do: not one that let go, or had reported.
        from .goal_delivery import Deliveries
        box, goal = Deliveries(profile.dir), str(row["subject"])
        had = box.latest(goal) if box.path.exists() else None
        return had is not None and box.was_typed(goal) and box.holding(goal) and not box.done(goal, int(had["revision"])), 0
    if row["kind"] == SPLIT:
        from .goal_delivery import Deliveries
        box = Deliveries(profile.dir)
        return box.path.exists() and box.holding(str(row["subject"])), 0
    for env in _ops_after(inbox, int(row["seq"])):
        kind, goal = _goal_op(env)
        if goal == row["subject"] and kind not in _NO_ANSWER:
            return False, 0
    if row["kind"] in (SENT_BACK, LEFT):
        return True, 0                      # ours by the report, and nothing done about it since
    if row["condition"] == "report_unverified":
        return _reported_by_another(inbox, row, me), 0
    from .goal_delivery import Deliveries
    box = Deliveries(profile.dir)
    return (True if box.path.exists() and box.holding(str(row["subject"])) else None), 0


def _ops_after(inbox: Any, seq: int) -> Iterator[Any]:
    while page := inbox.after(seq, PAGE, only=KIND_OP):
        yield from page
        seq = int(page[-1].seq)


def _goal_op(env: Any) -> tuple[str, str]:
    """(kind, goal id) of an operation that did something to a goal; ("", "") of any other."""
    body = env.body if isinstance(env.body, dict) else {}
    op = body.get("op") if isinstance(body.get("op"), dict) else {}
    kind = str(op.get("kind") or "")
    if not (kind.startswith("goal.") or kind == "checkpoint.promise"):
        return "", ""
    outcome = body.get("outcome") if isinstance(body.get("outcome"), dict) else {}
    if outcome.get("result") in CHANGED_NOTHING:
        return "", ""
    named = op.get("body") if isinstance(op.get("body"), dict) else {}
    return kind, str(outcome.get("goal_id") or named.get("goal_id") or "")


def _reported_by_another(inbox: Any, row: dict[str, Any], me: str) -> bool:
    """Is the last thing done about this goal somebody else's report of it?"""
    for env in reversed(inbox.before(int(row["seq"]), BACK, only=KIND_OP)):
        kind, goal = _goal_op(env)
        if goal == row["subject"] and kind not in _NO_ANSWER:
            return kind == "goal.complete" and env.sender_id != me
    return False


def _thread_waits(inbox: Any, subject: str, me: str) -> tuple[bool, int]:
    from .review_loop import thread_subject
    from .review_wiring import thread_label
    said = [{"fromId": e.sender_id, "seq": int(e.seq), "ts": e.ts, "text": (e.text or "")[:debate.TEXT_MAX]}
            for e in inbox.before(inbox.last_seq() + 1, BACK, only=KIND_CHAT)
            if e.thread and e.sender_id and e.seq and not (e.to_id or e.to)
            and thread_subject(thread_label(e.room, e.thread)) == subject]
    # HOW LONG it has waited is the reviewer's to judge, by the hub's clock.
    for stall in debate.scan(subject, said, now=float("inf")):
        if stall.condition == debate.UNANSWERED and stall.waiting_for == me:
            return True, stall.seq
    return False, 0


__all__ = ["begin", "for_us", "give_back", "next_line", "note"]
