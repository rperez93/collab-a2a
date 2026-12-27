"""Private intake, the client half (S2.12): a request refined before it is work.

A person's request is not a goal yet. It is an INTAKE: their words, private to
two parties — the requester and whoever handles it (by default the agent the
request came from, which knows the context best). The handler asks what it
needs to know; the requester answers; the handler settles a brief — one
objective and the checks that say it is done — and only then is a goal
committed, holding exactly that brief. Nothing is dispatched before.

Every step is an operation through the outbox (`operations.submit`): on disk
before it is sent, the same op_id until the hub answers. The intake's id is
minted HERE, at the source, so a retry and its original are one intake.

What this module keeps locally is `intakes.json`: the intakes this participant
is a party to, its role in each, the revision it last saw and which of their
questions and answers have been put in front of the agent — so after a
reconnect a pending question is shown again if it was never shown, and never
twice (`intake_notices`).

A PERSON'S WORDS ARE THEIRS. They go to the hub inside the op and nowhere
else: never into a trace or a diagnostic record, bounded by the schema, and
scrubbed wherever they are printed.
"""
from __future__ import annotations

import contextlib
import json
import re
import secrets
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

#: Intakes remembered locally per participant. The hub caps a requester's open
#: intakes far below this; 64 keeps the file small and every live one in it.
MAX_KEPT = 64

FINAL = ("cancelled", "committed", "superseded")

_lock = threading.RLock()


class IntakeError(RuntimeError):
    """A sentence for the person; nothing was sent."""


class StillQueued(IntakeError):
    """Not recorded YET: it is on this machine's disk, and goes out by itself. Whoever hears «not sent» sends it twice."""

    def __init__(self, text: str, op_id: str = "") -> None:
        super().__init__(text)
        self.op_id = op_id


class AnsweredAlready(IntakeError):
    """The question had its answer when this one came: the hub kept that one."""


class HadIt(IntakeError):
    """The hub knows this id, from too long ago to say how it ended (`operations.had_it`)."""


def new_id() -> str:
    return "in_" + secrets.token_hex(12)


def new_question_id() -> str:
    return "q_" + secrets.token_hex(6)


#: What each field of an operation is to whoever typed it.
_CALLED = {"text": "the text", "objective": "the objective", "acceptance": "a check", "question": "the question",
           "reason": "the reason", "known": "what is known", "recommended": "what is recommended", "answer": "the answer"}


def _said_plainly(exc: Any) -> str:
    """The schema's refusal for a person. «not sent: body.text» named a field nobody had typed, and not
    what was wrong with it; the refusals that are sentences already stay as they are."""
    where, _, more = str(exc.detail or "").partition(" ")
    field = re.sub(r"\[\d+\]", "", where).rpartition(".")[2]
    named = _CALLED.get(field, f"`{field}`" if field else "it")
    if exc.code == "empty":
        return f"{named} is empty"
    if exc.code == "too_long" and more:
        return f"{named} {more}"
    if exc.code == "control_character":
        return (f"{named} has a character that cannot be seen or would act on a terminal{f' {more}' if more else ''}: "
                "type it again without it")
    return exc.detail or exc.code


def build(profile: Any, kind: str, body: dict[str, Any], *, target: str = "",
          intake: dict[str, Any] | None = None) -> dict[str, Any]:
    """One validated operation. Raises `IntakeError` with the schema's reason."""
    from .. import orchestration_schema as schema
    op: dict[str, Any] = {"op_id": schema.new_op_id(), "kind": kind,
                          "session": profile.session_id, "body": body}
    if target:
        op["target"] = {"participant": target}
    if intake is not None:
        op["intake"] = intake
    try:
        return schema.validate(op, enabled_only=True)
    except schema.Invalid as exc:
        raise IntakeError(f"not sent: {_said_plainly(exc)}") from None


# --- the local record -------------------------------------------------------------

def _path(profile: Any) -> Path:
    return Path(profile.dir) / "intakes.json"


def known(profile: Any) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(_path(profile).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, dict)}


_inside = threading.local()


@contextmanager
def _alone(profile: Any) -> Iterator[None]:
    """Nobody else changes this participant's record meanwhile, IN THIS PROCESS OR ANOTHER. A command and the listener
    are two, and each reads the whole file and writes the whole file: with both at it some 26 of 60 rows were lost
    (2026-12-22). The lost row of a request whose answer was lost too was its only trace, and the same command typed
    again made a second one. Entered again by the same thread it is held already.

    NOT COVERED: which lines were shown (`notified`) is worked out by its writers BEFORE they come here, so of two at
    one moment the later leaves out what the other had just noted, and one line may be shown twice. No request is lost
    or made twice by it."""
    with _lock:
        if getattr(_inside, "held", False):
            yield
            return
        with _path(profile).with_name("intakes.lock").open("a") as lock:
            with contextlib.suppress(ImportError, OSError):
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)            # the system's own: let go of when the file is closed, or its holder dies
            _inside.held = True
            try:
                yield
            finally:
                _inside.held = False


def remember(profile: Any, intake_id: str, **fields: Any) -> dict[str, Any]:
    """Merge `fields` into this intake's local row; keep the newest `MAX_KEPT`."""
    from ..atomic import discard, scratch
    with _alone(profile):
        data = known(profile)
        row = data.pop(intake_id, {"notified": []})
        role = fields.pop("role", None)
        if role:
            # A request the agent handles itself has both parties here.
            fields["roles"] = sorted((set(row.get("roles") or []) - {"candidate"}) | {role})
        row = {**row, **fields}
        data[intake_id] = row
        data = dict(list(data.items())[-MAX_KEPT:])
        path = _path(profile)
        tmp = scratch(path)
        try:
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.chmod(0o600)
            tmp.replace(path)
        finally:
            discard(tmp)
        return row


# --- the steps ----------------------------------------------------------------------

def _submitted(profile: Any, op: dict[str, Any]) -> dict[str, Any]:
    """Send through the outbox; the hub's outcome, or `IntakeError` saying why not."""
    from .operations import HAD_IT, Backpressure, had_it, submit
    try:
        outcome = submit(profile, op)
    except Backpressure as full:
        raise IntakeError(str(full)) from None
    state = outcome.get("state")
    if state == "recorded":
        return outcome.get("operation") if isinstance(outcome.get("operation"), dict) else {}
    if outcome.get("code") == "expired_unanswered":
        # Sent, never answered, past its lifetime (F4): unknown, not refused.
        raise IntakeError(f"{str(outcome.get('detail') or '')[:200]}; it is not sent again – "
                          "`collab intake show` says whether it landed")
    if state == "expired" and had_it(op.get("kind"), outcome):
        raise HadIt(HAD_IT)
    if state in ("refused", "expired"):
        from ..server.policy import REFUSAL_CHARS
        raise IntakeError(f"refused by the hub ({outcome.get('code') or state}: "
                          f"{str(outcome.get('detail') or '')[:REFUSAL_CHARS]})")
    if outcome.get("reason") == "deferred":
        raise StillQueued(f"not recorded yet: the hub asked to wait {outcome.get('retry_after')} s; "
                          "it stays queued on this machine and is sent again then", str(op.get("op_id") or ""))
    if outcome.get("error") == "WrongSession":
        raise StillQueued(f"{outcome.get('detail')} – it stays queued on this machine and is sent "
                          "again; `collab intake show` says when it has landed", str(op.get("op_id") or ""))
    raise StillQueued("no answer from the hub yet – it stays queued on this machine and is "
                      "sent again; `collab intake show` says when it has landed", str(op.get("op_id") or ""))


#: How a reason says already that nothing left this machine: ours, and the client's own (`unreached.said`).
UNSENT = ("nothing was sent", "nothing of yours was sent", "this request was not sent")


def unsent(said: str) -> str:
    """The end of a command that wanted to send something and could not read what it needed first. Without it whoever typed it
    could not tell whether to type it again; and said once, where the client's own reason has it already."""
    return said if any(ending in said.lower() for ending in UNSENT) else f"{said}; nothing was sent"


def whom(name: str, exc: Exception) -> str:
    """Why a name could not be made into somebody: THE ONE SENTENCE FOR EVERY COMMAND that asks the hub for a name (`HubClient.resolve_recipient`). Only
    where the list was read does nobody have it: with the hub out of reach nobody was looked up, and whoever had typed the name right went looking for
    the fault in it."""
    from .hub_client import NoSuchMember
    return str(exc) if isinstance(exc, NoSuchMember) else unsent(f"cannot look up {name} ({exc})")


def _current(profile: Any, intake_id: str, *, to_send: bool = True) -> dict[str, Any]:
    """The hub's whole record of an intake this participant is a party to. `to_send`: it is read for a step that sends."""
    from ..routes import options
    from .hub_client import HubClient, HubError
    try:
        with HubClient(profile.url, profile.token, session=getattr(profile, "session_id", ""),
                       state_dir=getattr(profile, "dir", None), **options(profile)) as hub:
            return hub.intake(intake_id)
    except HubError as exc:
        said = f"cannot read {intake_id} ({exc})"
        raise IntakeError(unsent(said) if to_send else said) from None


def _ref(profile: Any, intake_id: str) -> dict[str, Any]:
    row = _current(profile, intake_id)
    return {"id": row["id"], "revision": int(row["revision"])}


#: A request in one of these is over: the same words again are a NEW request.
#: `gone` is the hub no longer showing it to us; `refused`, never recorded.
CLOSED = ("committed", "cancelled", "gone", "refused", "expired")


def create(profile: Any, text: str, *, to: str = "", supersedes: dict[str, Any] | None = None,
           reply_room: str = "") -> dict[str, Any]:
    """A new request (or a new revision of one, with `supersedes`)."""
    # THE SAME REQUEST, RETRIED, IS THE SAME INTAKE (review C5). With no
    # answer the id used to be lost, and typing the command again made a
    # second request. Kept here by a digest of what was asked — never the
    # words — and the queued op itself is sent again.
    import hashlib
    from .operations import FORMER_HOST, Backpressure, Outbox, had_it
    asked = hashlib.sha256(json.dumps([text, to, supersedes, reply_room]).encode()).hexdigest()[:24]
    # LOOKED FOR AND WRITTEN DOWN IN ONE: typed twice at one moment, each found none and made its own.
    with _alone(profile):
        rows = known(profile)
        # WHILE IT IS OPEN, NOT ONLY WHILE IT IS QUEUED (F9). Once the hub had
        # recorded it the digest no longer matched a queued row, and the same
        # command typed again – by a person who did not see the first answer –
        # made a second request for the same thing.
        same = next((k for k, row in reversed(list(rows.items()))
                     if row.get("asked") == asked and row.get("state") not in CLOSED), None)
        queued = Outbox(profile.dir).get(rows[same]["op_id"]) if same and rows[same].get("op_id") else None
        if same and queued is not None and queued["state"] in ("refused", "withdrawn") or (
                same and queued is not None and queued["state"] == "expired"
                and queued["answer"].get("code") != "expired_unanswered"
                and not had_it("intake.create", queued["answer"])):
            # NEVER RECORDED: over. The same words now are a new request.
            remember(profile, same, state="refused")
            same = None
        if same and queued is not None and queued["state"] == FORMER_HOST and Outbox(profile.dir).again(rows[same]["op_id"]):
            # THE SAME WORDS, TYPED AGAIN after its host had lost the session: the same request, and now to the host that has it.
            queued = {**queued, "state": "queued"}
        if same and not (queued is not None and queued["state"] == "queued"):
            # RECORDED – or sent and never answered, which may have been: it is
            # that request, said as such. Recorded by the listener with nobody
            # in front of it, the row here still said «queued»; now it does not.
            if rows[same].get("state") == "queued":
                remember(profile, same, state="received")
            return {"id": same, "revision": int(rows[same].get("revision") or 1),
                    "result": "already_sent",
                    "state": "received" if rows[same].get("state") == "queued" else str(rows[same].get("state") or "")}
        if same:
            intake_id, op = same, queued["op"]
        else:
            intake_id = supersedes["id"] if supersedes else new_id()
            body: dict[str, Any] = {"id": intake_id, "text": text}
            if reply_room:
                body["reply_room"] = reply_room
            if supersedes:
                body["supersedes"] = supersedes
            op = build(profile, "intake.create", body, target=to)
            try:
                # IN THE OUTBOX BEFORE IT IS WRITTEN DOWN HERE. The other way round a second command found the note with
                # nothing behind it and said «already sent»; so did every one after a crash between the two.
                Outbox(profile.dir).enqueue(op)
            except Backpressure as full:
                raise IntakeError(str(full)) from None
        remember(profile, intake_id, role="requester", revision=1, state="queued", asked=asked,
                 op_id=op["op_id"])
    try:
        outcome = _submitted(profile, op)
    except HadIt:
        # IT IS THERE, and the words typed again are that request, as they were before its host was known for a former one. Taken
        # for a refusal, the same words once more made a second one.
        row = known(profile).get(intake_id) or {}
        state = "received" if row.get("state") in (None, "", "queued") else str(row["state"])
        remember(profile, intake_id, state=state)
        return {"id": intake_id, "revision": int(row.get("revision") or 1), "result": "already_sent", "state": state}
    except IntakeError as exc:
        raise IntakeError(f"{exc} – request {intake_id}; the same command again sends the same "
                          "request, not a second one") from None
    revision = int(outcome.get("revision") or 1)
    remember(profile, intake_id, role="requester", revision=revision,
             state=str(outcome.get("result") or "received"))
    return {"id": intake_id, "revision": revision, "result": outcome.get("result")}


def change(profile: Any, intake_id: str, text: str) -> dict[str, Any]:
    """The requester's own request, said anew: its next revision, refined again by the same handler.

    THE SAME WORDS AGAIN CHANGE NOTHING. With no answer the first time, the command typed again
    would otherwise make a third revision of a request that was changed once, and take back
    whatever its handler had settled meanwhile."""
    row = _current(profile, intake_id)
    ref = {"id": row["id"], "revision": int(row["revision"])}
    if row.get("requester_id") != getattr(profile, "participant_id", ""):
        raise IntakeError("only who made a request changes it")
    if row.get("state") == "cancelled":
        raise IntakeError(f"{intake_id} is cancelled, and does not come back – make a new one with `collab intake new`")
    if row.get("text") == text:
        return {**ref, "result": "unchanged", "goal_id": row.get("goal_id") or ""}
    if row.get("goal_id") and _verified(profile, row["goal_id"]):
        # THE HUB TAKES THE CHANGE and then no goal from it: a verified goal is not revised, and
        # a request that produced one sets no other. Its handler would settle it for nothing.
        raise IntakeError(f"{row['goal_id']}, the goal it became, is done and verified – ask for what comes next with "
                          "`collab intake new`")
    outcome = _submitted(profile, build(profile, "intake.create", {"id": ref["id"], "text": text, "supersedes": ref}))
    revision = int(outcome.get("revision") or ref["revision"] + 1)
    # `asked` GOES: it is the digest of the words the request was made with, and those words
    # typed again are no longer this request.
    remember(profile, intake_id, role="requester", revision=revision, asked="",
             state="refining" if row.get("handler_id") else "received")
    return {**ref, "revision": revision, "result": outcome.get("result"), "goal_id": row.get("goal_id") or "",
            "handler_id": row.get("handler_id") or ""}


def _verified(profile: Any, goal_id: str) -> bool:
    from ..routes import options
    from .hub_client import HubClient, HubError
    try:
        with HubClient(profile.url, profile.token, session=getattr(profile, "session_id", ""),
                       state_dir=getattr(profile, "dir", None), **options(profile)) as hub:
            return hub.goal(goal_id).get("state") == "verified"
    except HubError:
        return False                                        # not known: the hub decides


def _held(hub: Any, intake_id: str, me: str) -> dict[str, Any] | None:
    """The request, if `me` handles it and it is not over."""
    from .hub_client import OpRefused
    try:
        row = hub.intake(intake_id)
    except OpRefused as exc:
        if exc.status in (403, 404):
            return None
        raise                                               # «not now» is not «not yours»
    return row if me and row.get("handler_id") == me and row.get("state") not in FINAL else None


def claim(profile: Any, intake_id: str, revision: int | None = None) -> dict[str, Any]:
    if revision is None:
        from ..routes import options
        from .hub_client import HubClient, HubError
        try:
            with HubClient(profile.url, profile.token, session=getattr(profile, "session_id", ""),
                           state_dir=getattr(profile, "dir", None), **options(profile)) as hub:
                listed = {r.get("id"): r for r in hub.intakes()}
                held = _held(hub, intake_id, getattr(profile, "participant_id", "")) if intake_id not in listed else None
        except HubError as exc:
            raise IntakeError(unsent(f"cannot list open requests ({exc})")) from None
        if held:
            # ALREADY OURS: what was asked for is so. It read «not open to claim».
            revision = int(held["revision"])
            remember(profile, intake_id, role="handler", revision=revision, state=str(held["state"]), handed=0)
            return {"id": intake_id, "revision": revision, "result": "already_claimed"}
        row = listed.get(intake_id)
        if row is None:
            raise IntakeError(f"{intake_id} is not open to claim (it is claimed, finished, "
                              "or not addressed to you)")
        revision = int(row.get("revision") or 1)
    op = build(profile, "intake.claim", {"intake": {"id": intake_id, "revision": revision}})
    outcome = _submitted(profile, op)
    # Whoever takes it at this revision reads it as it is: no word that it changed, nor – from
    # a first pass that gave it up (`refine`) – that it was claimed for them.
    if known(profile).get(intake_id, {}).get("handed"):
        remember(profile, intake_id, handed=0)
    remember(profile, intake_id, role="handler", revision=revision, state="refining", notified=sorted(
        set(known(profile).get(intake_id, {}).get("notified") or []) | ({f"changed:{revision}"} if revision > 1 else set())))
    return {"id": intake_id, "revision": revision, "result": outcome.get("result")}


def ask(profile: Any, intake_id: str, question: str, *, known_text: str = "",
        recommendation: str = "") -> dict[str, Any]:
    ref = _ref(profile, intake_id)
    question_id = new_question_id()
    body: dict[str, Any] = {"intake": ref, "question_id": question_id, "question": question}
    if known_text:
        body["known"] = known_text
    if recommendation:
        body["recommendation"] = recommendation
    outcome = _submitted(profile, build(profile, "intake.clarify", body))
    remember(profile, intake_id, role="handler", revision=ref["revision"],
             state="awaiting_clarification")
    return {**ref, "question_id": question_id, "result": outcome.get("result")}


def answer(profile: Any, intake_id: str, question_id: str, text: str) -> dict[str, Any]:
    ref = _ref(profile, intake_id)
    outcome = _submitted(profile, build(profile, "intake.respond", {
        "intake": ref, "question_id": question_id, "answer": text}))
    row = known(profile).get(intake_id, {})
    remember(profile, intake_id, role="requester", revision=ref["revision"],
             notified=sorted(set(row.get("notified") or []) | {question_id}))
    return {**ref, "question_id": question_id, "result": outcome.get("result")}


def ready(profile: Any, intake_id: str, objective: str, checks: list[str],
          after: list[str] | None = None, subagents: bool = False) -> dict[str, Any]:
    """Settle the brief: the objective and the checks, with nothing open.

    It does NOT commit the goal. `collab goal set --intake ID [--to NAME]`
    does, once, with exactly this brief — and that is the step that says WHO
    does it (and, through their published binding, which thread it reaches).
    Committing here too would make the second step `intake_used`, and a goal
    committed here names nobody, so it could never be delivered.

    `after`: goals it waits for. It is held until the last of them is verified.
    `subagents`: whoever does it is told that it may use sub-agents of its own.
    """
    ref = _ref(profile, intake_id)
    outcome = _submitted(profile, build(profile, "intake.ready", {
        "intake": ref, "objective": objective, "acceptance": list(checks),
        **({"depends_on": list(dict.fromkeys(after))} if after else {}),
        **({"subagents": True} if subagents else {})}))
    remember(profile, intake_id, role="handler", revision=ref["revision"], state="ready")
    return {**ref, "result": outcome.get("result")}


def cancel(profile: Any, intake_id: str, reason: str = "") -> dict[str, Any]:
    ref = _ref(profile, intake_id)
    body: dict[str, Any] = {"intake": ref}
    if reason:
        body["reason"] = reason
    outcome = _submitted(profile, build(profile, "intake.cancel", body))
    # WHO CANCELLED IT KNOWS. The line «was cancelled» is for the other party; kept as
    # shown here, or this agent is woken for its own act at the next pass there is – after
    # a restart, that may be a day later.
    row = known(profile).get(intake_id, {})
    remember(profile, intake_id, revision=ref["revision"], state="cancelled",
             notified=sorted(set(row.get("notified") or []) | {"cancelled"}))
    return {**ref, "result": outcome.get("result")}


def show(profile: Any, intake_id: str) -> dict[str, Any]:
    row = _current(profile, intake_id, to_send=False)
    with contextlib.suppress(Exception):
        remember(profile, intake_id, revision=int(row["revision"]), state=str(row.get("state") or ""))
    return row


def listing(profile: Any) -> dict[str, Any]:
    """What this participant could claim, and the intakes it is a party to."""
    from ..routes import options
    from .hub_client import HubClient, HubError
    try:
        with HubClient(profile.url, profile.token, session=getattr(profile, "session_id", ""),
                       state_dir=getattr(profile, "dir", None), **options(profile)) as hub:
            open_rows = hub.intakes()
    except HubError as exc:
        raise IntakeError(f"cannot list open requests ({exc})") from None
    return {"open": open_rows, "mine": known(profile)}


__all__ = ["AnsweredAlready", "IntakeError", "StillQueued", "MAX_KEPT", "answer", "ask", "build", "cancel", "change", "claim", "create",
           "known", "listing", "new_id", "ready", "remember", "show"]
