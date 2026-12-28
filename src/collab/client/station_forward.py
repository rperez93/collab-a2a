"""A participant daemon's half of a launch or wake: hand it to the station, report back.

The hub records `launch.request` and `wake.request` and delivers them, as op
events, to participants that advertised orchestration. It executes nothing. On
the machine that owns the request, the ISSUER's own daemon — exactly one
process, so each status is reported once — hands the operation to this user's
station over its private socket and submits `launch.status` / `wake.status`
with its own token AS THE STATE CHANGES: the station replies `reserved` at
once and carries the launch out on a worker, and this side follows it through
`status(op_id)` until it ends.

THE FEED IS NOT THE JOURNAL. An op event is recorded in the inbox before it is
forwarded, and a daemon that dies in between would never forward it — the
feed resumes after it. So forwarding runs as a CATCH-UP over the inbox from a
persisted cursor (`station-forward.json`), on every op event, at start, after
every reconnect and on the heartbeat. The cursor moves past an op only AFTER
the station acknowledged its reservation; a repeat is harmless, because the
station's journal claims an op_id once and answers a repeat from its record.

It never starts the station: a daemon has no terminal to hand it. No station
yet is not reported — the request stays behind the cursor and is handed over
when one is running (the CLI that issued it starts it).

REPLAYS ARE EXPECTED. Status op_ids are DERIVED from the request and the state,
so a transition reported twice is answered by the hub from its ledger. The
brief, the one effect that is not naturally idempotent, is single-flight per
request (a lock) and remembered once sent.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable
from ..private_dirs import private_open, private_text

logger = logging.getLogger(__name__)

STATUS_OF = {"launch.request": "launch.status", "wake.request": "wake.status"}
IN_FLIGHT = ("reserved", "started", "submitted", "requested")
ENDED = ("joined", "failed", "unavailable", "needs_local_action")

#: Bounded state: briefed and watched requests kept per participant. A request
#: lives at most `orchestration_schema.TTL_MAX`; 512 is far past what one
#: participant issues in that time.
MAX_KEPT = 512

#: Attempts at one status submission when the hub gave no answer. The SAME op
#: each time (its id is derived), so a late first attempt and a retry are one.
SUBMIT_ATTEMPTS = 3

#: How often a launch in flight is asked about, and for how long in all: the
#: station's own `LAUNCH_DEADLINE` plus a margin for the exchange itself.
FOLLOW_EVERY = 0.5
FOLLOW_FOR = 120.0

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
_following: set[str] = set()


def _lock_for(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


ALREADY_RUNNING = "already running"
#: A machine that takes launches and has no window left to start one in.
NO_WINDOW = "no window to start in on that machine; its owner opens one with `collab remote-launch allow`"
#: What whoever asked says to end a request of their own (`bring_on.take_back`).
TAKEN_BACK = "taken back by whoever asked for it"
#: The hub's own, of a launch that nobody spoke of (`server/remote_launch.expire`).
NO_WORD = "it ended with no word from the machine it was given to"
NO_WORD_BEGUN = NO_WORD + "; an agent may have been started there"

#: EVERY SENTENCE THAT MAY STAND BESIDE A STATE ON ITS WAY BETWEEN MACHINES. A station's own detail names programs, folders
#: and panes, and stays where it is (`status_operation`). Held on the reading side as well: a machine that sends words of
#: its own would have them shown to the asker, and typed into the asker's agent's window in Collab's voice.
SENTENCES = {"already_running": ALREADY_RUNNING, "no_window": NO_WINDOW, "taken_back": TAKEN_BACK, "no_word": NO_WORD,
             "no_word_begun": NO_WORD_BEGUN}


def sentence_key(said: dict[str, Any]) -> str:
    """Which of ours a status carries; "" for any other words. WHAT IS KEPT AND SHOWN IS TAKEN FROM THE LIST BY THIS, and is
    never the text that came: one that only looks the same is another text."""
    detail = said.get("detail")
    return next((key for key, ours in SENTENCES.items() if ours == detail), "")


def sentence(said: dict[str, Any]) -> str:
    return SENTENCES.get(sentence_key(said), "")


def status_op_id(request_op_id: str, state: str = "") -> str:
    """The same status op_id for the same request and state, from any retry or replay."""
    return "op_" + hashlib.sha256(f"status:{request_op_id}:{state}".encode()).hexdigest()[:32]


def status_operation(op: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    from .. import orchestration_schema as schema
    body: dict[str, Any] = {"of": op["op_id"], "state": result.get("state") or "failed"}
    if body["state"] not in schema.LAUNCH_STATES:
        body["state"] = "reserved" if body["state"] in IN_FLIGHT else "failed"
    # ONE BODY PER (request, state). The op_id is derived from the two, so a
    # second report of the same state with a different body — a participant
    # id learned between two polls — would be `op_id_reused` at the hub. So
    # each state carries only what that state settles: in flight, nothing
    # more; joined, who; an ending, its class. Never free text that can vary.
    if body["state"] in ("joined", "started") and result.get("participant_id"):
        body["participant"] = str(result["participant_id"])
    if body["state"] == "joined" and result.get("already_running"):
        # It started nobody: whoever asked from another machine is not to brief an
        # agent that was at work already as though it had come for this (L7).
        body["detail"] = ALREADY_RUNNING
    if body["state"] == "needs_local_action" and result.get("sentence") == "no_window":
        # BY A MARK, never by the station's own detail, which may name a pane, a folder or a program: every member can
        # read this. The sentence says what its owner types; «needs_local_action» alone had whoever asked guess at it.
        body["detail"] = NO_WINDOW
    if body["state"] not in ("reserved", "started", "joined") and result.get("class") in schema.ERROR_CLASSES:
        body["class"] = result["class"]
    return schema.validate({"op_id": status_op_id(op["op_id"], body["state"]),
                            "kind": STATUS_OF[op["kind"]], "session": op["session"],
                            "body": body}, enabled_only=True)


# --- the small persisted state ------------------------------------------------------

def _state_path(profile) -> Path:
    return Path(profile.dir) / "station-forward.json"


def _load(profile) -> dict[str, Any]:
    try:
        data = json.loads(_state_path(profile).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {"cursor": int(data.get("cursor") or 0) if str(data.get("cursor", "0")).isdigit() else 0,
            "briefed": [x for x in data.get("briefed") or [] if isinstance(x, str)],
            "watching": {k: v for k, v in (data.get("watching") or {}).items()
                         if isinstance(k, str) and isinstance(v, dict)},
            "reported": {k: v for k, v in (data.get("reported") or {}).items()
                         if isinstance(k, str) and isinstance(v, str)},
            "awaiting_reply": {k: v for k, v in (data.get("awaiting_reply") or {}).items()
                               if isinstance(k, str) and isinstance(v, str)},
            # Our own launches that another machine carries out: the brief is ours
            # to send, once its agent has joined.
            "away": {k: v for k, v in (data.get("away") or {}).items()
                     if isinstance(k, str) and isinstance(v, dict) and isinstance(v.get("op"), dict)}}


def _save(profile, data: dict[str, Any]) -> None:
    from ..atomic import discard, scratch
    data = {**data, "briefed": data["briefed"][-MAX_KEPT:],
            "watching": dict(list(data["watching"].items())[-MAX_KEPT:]),
            "reported": dict(list(data["reported"].items())[-MAX_KEPT:]),
            "away": dict(list((data.get("away") or {}).items())[-MAX_KEPT:]),
            "awaiting_reply": dict(list((data.get("awaiting_reply") or {}).items())[-MAX_AWAITING:])}
    path = _state_path(profile)
    tmp = scratch(path)
    try:
        private_text(tmp, json.dumps(data))
        tmp.replace(path)
    finally:
        discard(tmp)


def _update(profile, change) -> dict[str, Any]:
    with _lock_for(f"state:{profile.dir}"):
        data = _load(profile)
        change(data)
        _save(profile, data)
        return data


# --- reporting ----------------------------------------------------------------------

def _hub(profile):
    """A client for this profile's hub, over the route the CLI and daemon use.

    `routes.options` supplies the session's own certificate when `profile.url`
    is the secure local route. Without it (review D1) every request from here
    failed verification on that route: statuses and briefs were not sent, and
    GET /policy answered «unreadable», so the station refused every launch.
    """
    from ..routes import options
    from .hub_client import HubClient
    return HubClient(profile.url, profile.token, session=getattr(profile, "session_id", ""),
                     state_dir=getattr(profile, "dir", None), **options(profile))


def _submit(profile, status: dict[str, Any]) -> bool:
    """Submit one status, retried with the SAME op when the hub gave no answer."""
    from .hub_client import HubError, OpRefused
    for attempt in range(SUBMIT_ATTEMPTS):
        try:
            with _hub(profile) as hub:
                hub.submit_op(status)
            return True
        except OpRefused as exc:
            if exc.code == "op_id_reused":
                # Our own derived id: an earlier submit of this state landed
                # and its answer was lost. It is recorded; do not retry it.
                return True
            logger.warning("the hub refused a %s (%s)", status["kind"], exc.code)
            return False
        except (HubError, OSError) as exc:
            logger.warning("reporting %s failed (%s); attempt %d", status["kind"],
                           type(exc).__name__, attempt + 1)
            time.sleep(min(4.0, 1.0 * (2 ** attempt)))
    return False


def _report(profile, op: dict[str, Any], result: dict[str, Any]) -> None:
    """Report this request's state if it changed; on `joined`, the brief, once."""
    state = str(result.get("state") or "failed")
    with _lock_for(f"op:{op['op_id']}"):                 # single flight per request
        data = _load(profile)
        if data["reported"].get(op["op_id"]) != state:
            if _submit(profile, status_operation(op, result)):
                _update(profile, lambda d: d["reported"].__setitem__(op["op_id"], state))
        brief = op["body"].get("brief") or ""
        target = result.get("participant_id") or ""
        # Only to an agent THIS request launched or woke: an «already running»
        # answer to a launch caused nothing, and a brief landing on the agent
        # already in the slot would read as though it had (L7). The person is
        # told it was already running; `collab send --to` reaches it.
        caused = not (op["kind"] == "launch.request" and result.get("already_running"))
        if brief and target and state == "joined" and caused:
            _brief(profile, op, target, result.get("name") or None)


def _brief(profile, op: dict[str, Any], target: str, name: str | None = None) -> bool:
    """Send the request's brief to the agent it brought, once; False to try again later."""
    from ..protocol import KIND_CHAT, Envelope
    from .hub_client import HubError
    if op["op_id"] in _load(profile)["briefed"]:
        return True
    # As a direct message, so the target's existing waker types its
    # one pointer line. No new typing code anywhere.
    try:
        # THE HUB'S DELIVERY KEY makes this exactly-once at the hub:
        # `Store.append_once` records one event per (sender, key), so a
        # crash between the hub accepting it and the remember below,
        # and the replay after it, still leaves ONE message.
        with _hub(profile) as hub:
            hub.send(Envelope(kind=KIND_CHAT, text=op["body"]["brief"], sender=profile.name, to=name, to_id=target,
                              body={"collab_worker_delivery": f"brief:{op['op_id']}"}))
        _update(profile, lambda d: d["briefed"].append(op["op_id"]))
        _await_reply(profile, target, op["op_id"])
        return True
    except (HubError, OSError, ValueError) as exc:
        logger.warning("the brief for %s was not delivered (%s)", op["op_id"], type(exc).__name__)
        return False


def _away(profile, env) -> None:
    """How a launch of ours that another machine carries out is going, by its executor's own word on
    the feed: once it has brought an agent, that agent gets our brief (S2.6). The hub took the
    report from nobody but the executor it chose and us."""
    body = env.body if isinstance(env.body, dict) else {}
    op, issuer = body.get("op"), body.get("issuer")
    if not isinstance(op, dict):
        return
    said = op.get("body") if isinstance(op.get("body"), dict) else {}
    if op.get("kind") == "launch.request" and issuer == profile.participant_id:
        if not for_this_machine(op) and said.get("brief") and isinstance(op.get("op_id"), str):
            _update(profile, lambda d: d["away"].setdefault(op["op_id"], {"op": op}))
    elif op.get("kind") == "launch.status" and issuer != profile.participant_id:
        of, state = said.get("of"), said.get("state")
        if isinstance(of, str) and (state in ENDED or state == "uncertain" and not issuer):
            from .operations import Outbox
            # `uncertain` only by the hub's own word, which it gives once the request is over: the station's may be settled yet.
            with contextlib.suppress(sqlite3.Error, OSError):
                Outbox(profile.dir).ended_away(of, {"state": state, "class": said.get("class"), "sentence": sentence_key(said)})
        if of not in _load(profile)["away"] or state not in ENDED:
            return
        joined = state == "joined" and said.get("detail") != ALREADY_RUNNING and isinstance(said.get("participant"), str)
        # KEPT until it is sent: a hub that did not answer is asked again by the next pass.
        _update(profile, lambda d: d["away"][of].update(to=said["participant"]) if joined else d["away"].pop(of, None))


def _brief_those_away(profile) -> None:
    for op_id, row in _load(profile)["away"].items():
        if isinstance(row.get("to"), str) and _brief(profile, row["op"], row["to"]):
            _update(profile, lambda d: d["away"].pop(op_id, None))


def report_ending(profile, op: dict[str, Any], result: dict[str, Any]) -> bool:
    """Tell the hub how a request ended that never reached the station; has it heard?"""
    if _load(profile)["reported"].get(op["op_id"]) == result["state"]:
        return True
    if not _submit(profile, status_operation(op, result)):
        return False
    _update(profile, lambda d: d["reported"].__setitem__(op["op_id"], result["state"]))
    return True


def _follow(profile, op: dict[str, Any]) -> None:
    """Report each transition of a launch in flight until it ends, bounded."""
    from .station_ipc import StationClient, StationError
    key = f"{profile.dir}:{op['op_id']}"
    if key in _following:
        return
    _following.add(key)
    try:
        deadline = time.monotonic() + FOLLOW_FOR
        while time.monotonic() < deadline:
            try:
                result = StationClient.connect(profile.session_id).status(op_id=op["op_id"])
            except StationError:
                time.sleep(FOLLOW_EVERY * 4)
                continue
            _report(profile, op, result)
            if result.get("state") not in IN_FLIGHT:
                break
            time.sleep(FOLLOW_EVERY)
        _update(profile, lambda d: d["watching"].pop(op["op_id"], None))
    finally:
        _following.discard(key)


def for_this_machine(op: dict[str, Any]) -> bool:
    """Does this request name no machine, or this one? A machine that cannot say
    which it is answers no to every name."""
    named = (op.get("target") or {}).get("machine")
    if not named:
        return True
    from .. import peers
    try:
        return named == peers.machine_id()
    except (OSError, ValueError):
        return False


def forward(profile, op: dict[str, Any], issuer: str, *, hub_seq: int | None = None) -> dict[str, Any] | None:
    """Hand one request this participant issued to the station; report; follow.

    Returns the station's first reply; `{"state": "ignored"}` when this daemon
    is not the one to act (another participant issued it, it is not a valid
    request for this session); None ONLY when it could not be handed over (no
    station yet, no answer) — the caller then keeps it behind its cursor.
    Never raises.
    """
    from .. import orchestration_schema as schema
    ignored = {"state": "ignored"}
    if not isinstance(op, dict) or op.get("kind") not in STATUS_OF:
        return ignored
    if not profile.participant_id or issuer != profile.participant_id:
        return ignored
    try:
        op = schema.validate(op, enabled_only=True)
    except schema.Invalid:
        return ignored
    if op["session"] != profile.session_id:
        return ignored
    if not for_this_machine(op):
        # NOT OURS TO START (S2.6): the hub gave it to a station on the machine it
        # names. Handed over here as well, it was two agents for one request.
        # And nothing is said of it: the first ending the hub hears stands.
        return ignored
    try:
        ours = _asked_from_here(profile, op)
    except Exception as exc:                                  # noqa: BLE001
        logger.warning("whether %s was asked for here cannot be read now (%s)", op["op_id"], type(exc).__name__)
        return None                     # locked for a moment: it stays behind the cursor, for as long as it lives
    if not ours:
        logger.warning("%s %s names this participant and is not in its outbox: not carried out", op["kind"], op["op_id"])
        return ignored
    return hand_over(profile, op, issuer, hub_seq=hub_seq)


def _asked_from_here(profile, op: dict[str, Any]) -> bool:
    """Did this participant send it? THE FEED IS THE HUB'S WORD, and its host could put our name on a start of its own: it
    began on `unattended_start` alone, with a reason nobody here had given. Whatever we ask for is in our outbox before it is
    sent, for a day after its answer, and no request lives so long. Raises where that cannot be read."""
    from .. import orchestration_schema as schema
    from .operations import Outbox
    box = Outbox(profile.dir)
    row = box.get(op["op_id"]) if box.path.exists() else None
    return row is not None and not row["op"].get("unreadable") and schema.digest(row["op"]) == schema.digest(op)


def execute(profile, station: Any, op: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """`station.execute`, and once more with an invite where the agent is new to the session and this machine
    does not host it (S2.6). Raises what `station.execute` does, and `StationError` for a hub that did not
    answer: the request may be handed over again.

    ONE OF US AT A TIME. The command that asked and the daemon that reads the same request off the feed both
    come here, and an invite asked for a second time ends the first, which was being used."""
    from .. import routes
    from ..config import repo_for_home
    from .hub_client import HubError, OpRefused
    from .station_ipc import StationError
    if not (result := station.execute(op, **fields)).get("needs_invite"):
        return result
    with private_open(Path(profile.dir) / "launch-invite.lock", "a") as lock:
        with contextlib.suppress(ImportError, OSError):
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        wanted = (result := station.execute(op, **fields)).get("needs_invite")
        if not wanted:
            return result
        # THE ADDRESS FIRST: an invite nobody could use would be one of the three.
        if not (address := routes.for_a_newcomer(profile)):
            return {"op_id": op["op_id"], "slot": wanted.get("slot") or wanted["name"], "state": "unavailable", "class": "network",
                    "detail": "no address of this session answers that a new agent could join by"}
        try:
            with _hub(profile) as hub:
                slot, name = str(wanted.get("slot") or wanted["name"]), wanted["name"]
                try:
                    given = hub.launch_invite(op["op_id"], name, wanted["agent_kind"], *([slot] if slot != name else []))
                except OpRefused as no:
                    # BY THE SLOT'S OWN NAME where the one from our list is a member's, or the hub is one that knows
                    # a launched agent by its slot alone. No agent stays away for want of a name.
                    if name == slot or no.code not in ("name_taken", "another_slot"):
                        raise
                    name = slot
                    given = hub.launch_invite(op["op_id"], name, wanted["agent_kind"])
        except OpRefused as no:
            # THE HUB'S NO is the answer; what this machine lacks is only why it asked.
            return {"op_id": op["op_id"], "slot": wanted.get("slot") or wanted["name"], "class": "denied", "detail": f"{no.code}: {no.detail}"[:200],
                    "state": "needs_local_action" if no.code == "agents_not_admitted" else "unavailable"}
        except HubError as exc:
            raise StationError(f"the hub gave no invite for the launch ({type(exc).__name__})", "no_invite") from exc
        return station.execute(op, **fields, route={"url": address, "pin": routes.newcomers_pin(profile, address), "invite": given, "name": name, "repo": str(repo_for_home(profile.home))})


def hand_over(profile, op: dict[str, Any], issuer: str, *, hub_seq: int | None = None,
              remote: bool = False, not_taken: Callable[[], None] | None = None) -> dict[str, Any] | None:
    """Give a request that IS this daemon's to carry out to the station; report; follow. Its answers
    are `forward`'s. `remote`: another machine asked, and the station asks its owner's setting.

    None is «not known to be taken»: an answer that was lost, too. `not_taken` is called where it IS known
    that no station took it."""
    from .station_ipc import StationClient, StationError, StationNotRunning, StationRefused
    try:
        result = execute(profile, StationClient.connect(profile.session_id), op, issuer_id=issuer,
                         session_policy=session_policy(profile), hub_seq=hub_seq, **({"remote": True} if remote else {}))
    except StationNotRunning:
        if not_taken is not None:
            not_taken()
        return None
    except StationRefused as exc:
        if exc.kind == "stopping":
            if not_taken is not None:
                not_taken()
            return None                 # it took nothing: the next one is asked
        result = {"op_id": op["op_id"], "state": "failed", "class": "denied", "detail": str(exc)}
    except (StationError, OSError):
        return None                     # not handed over: stays behind the cursor
    except Exception as exc:                                  # noqa: BLE001
        logger.warning("handing %s to the station failed (%s)", op["kind"], type(exc).__name__)
        return None
    try:
        _report(profile, op, result)
        if result.get("state") in IN_FLIGHT:
            _update(profile, lambda d: d["watching"].__setitem__(op["op_id"], op))
            threading.Thread(target=_follow, args=(profile, op), daemon=True,
                             name="collab-station-follow").start()
    except Exception as exc:                                  # noqa: BLE001
        logger.warning("reporting %s failed (%s)", op["kind"], type(exc).__name__)
    return result


LEGACY = {"legacy": True}

#: How old the daemon's snapshot may be for its policy mode and revision to be
#: trusted without asking the hub. ITS OWN FIXED BOUND (review D2): it used to
#: borrow the roster's `participant_stale_after` (default 30 s, settable to an
#: hour), and for that long after `collab mode set` committed, a snapshot
#: fetched just before it still said «legacy» and the session layer was
#: skipped. 10 s is three refreshes at the default `participant_refresh_interval`
#: (3 s), so one late refresh does not send every request to the hub, and the
#: window in which a superseded mode can still be trusted is 10 s whatever the
#: roster settings say. A daemon refreshing slower than that simply makes each
#: request read GET /policy — correct, one bounded request dearer.
POLICY_FRESH_SECONDS = 10.0


def _fresh(fetched_at: Any, *, now: float | None = None) -> bool:
    import time as clock
    try:
        age = (clock.time() if now is None else now) - float(fetched_at)
    except (TypeError, ValueError):
        return False
    return 0 <= age <= POLICY_FRESH_SECONDS


#: Profiles whose session the hub itself has said is legacy, IN THIS PROCESS —
#: the CLI or the daemon that asks, not the station, which never reads the hub
#: itself. So «legacy is confirmed by the hub» holds once per calling process
#: (accepted by the lead in place of once per station start).
_legacy_confirmed: set[str] = set()


def session_policy(profile) -> dict[str, Any]:
    """The hub's current session policy for the station's re-check. THREE answers:

    * `{"legacy": True}` — a LEGACY session, ESTABLISHED: it has no envelope to
      apply. Said explicitly, never by absence (review P1): an absent field at
      the station is refused as unreadable, so a caller that forgets to pass
      it cannot turn the session layer off;
      it is answered only when a FRESH snapshot (`POLICY_FRESH_SECONDS`) says
      legacy and the hub has confirmed it once in this calling process, or
      when the hub says so now;
    * `{"revision", "doc"}` — the current record;
    * `{"unreadable": <why>, "revision"?}` — it could not be found out.

    Unreadable is not legacy (review F1). Reading «could not find out» as «no
    envelope» let one slow request to the hub remove the session layer from
    the station's check. The station refuses an unreadable layer exactly as
    it refuses an unreadable consent or local file.

    The snapshot names the mode and revision. A copy kept in
    `session-policy.json` is used only when its revision is the snapshot's;
    otherwise — or with no snapshot to ask — `GET /policy` is read, and its
    own mode decides.
    """
    from ..server.policy import DEFAULT_SESSION_POLICY
    from .daemon_files import DaemonPaths
    root = DaemonPaths(profile.dir).root
    mode, revision, fresh = None, None, False
    try:
        snapshot = json.loads((root / "snapshot.json").read_text())
        if isinstance(snapshot, dict):
            mode, revision = snapshot.get("mode"), snapshot.get("policy_revision")
            fresh = _fresh(snapshot.get("fetched_at"))
    except (OSError, ValueError):
        pass
    # A STALE SNAPSHOT DECIDES NOTHING (review P2). Its mode and revision are
    # trusted only while it is fresh; otherwise the hub is asked, and if it
    # cannot be, the answer is «unreadable» — never legacy, never the cache.
    key = str(profile.dir)
    if fresh and mode == "legacy" and key in _legacy_confirmed:
        return dict(LEGACY)
    kept = root / "session-policy.json"
    if fresh and mode not in (None, "legacy") and isinstance(revision, int):
        try:
            cached = json.loads(kept.read_text())
            if isinstance(cached, dict) and cached.get("revision") == revision and "doc" in cached:
                return cached
        except (OSError, ValueError):
            pass
    try:
        with _hub(profile) as hub:
            answer = hub._bounded_get("/ext/collab/v1/policy", params={}, maximum=64 * 1024,
                                      label="session policy")
        if not isinstance(answer, dict):
            raise ValueError("not an object")
    except Exception as exc:                                  # noqa: BLE001
        return {"unreadable": f"the session policy could not be read ({type(exc).__name__})",
                **({"revision": revision} if isinstance(revision, int) else {})}
    if answer.get("mode") == "legacy":
        # CONFIRMED by the hub, once per process: a session can leave legacy
        # and never return, so a «legacy» snapshot alone is never enough.
        _legacy_confirmed.add(key)
        return dict(LEGACY)
    _legacy_confirmed.discard(key)
    try:
        current_revision = int(answer.get("revision") or 0)
    except (TypeError, ValueError):
        return {"unreadable": "the hub answered a policy without a revision"}
    if isinstance(revision, int) and current_revision < revision:
        # Older than what the snapshot already said is current: not current.
        return {"unreadable": f"the hub answered revision {current_revision}, the session is at {revision}",
                "revision": revision}
    doc = answer.get("policy")
    current = {"revision": current_revision,
               "doc": doc if isinstance(doc, dict) else DEFAULT_SESSION_POLICY}
    with contextlib.suppress(OSError):
        from ..atomic import discard, scratch
        tmp = scratch(kept)
        try:
            private_text(tmp, json.dumps(current))
            tmp.replace(kept)
        finally:
            discard(tmp)
    return current


_session_policy = session_policy          # the name the earlier callers used


def catch_up(profile, events: list, *, skip: frozenset[int] = frozenset()) -> int:
    """Forward every request of ours in `events` past the cursor; return the new cursor.

    `events` are inbox envelopes after the cursor, oldest first. The cursor
    stops at the first request the station did not take (none running yet),
    so it is handed over on a later pass. Also resumes following requests a
    previous daemon was watching when it stopped.
    """
    from ..protocol import KIND_OP
    data = _load(profile)
    for op in list(data["watching"].values()):
        key = f"{profile.dir}:{op.get('op_id')}"
        if op.get("op_id") and key not in _following:
            threading.Thread(target=_follow, args=(profile, op), daemon=True,
                             name="collab-station-follow").start()
    at = cursor(profile)
    start = at
    for env in events:
        if env.seq is None or env.seq <= at:
            continue
        if env.seq in skip:
            # A feed row whose ledger answer was pruned (`outcome: null`): an
            # op more than an hour past its expiry. Never forwarded; passed.
            at = env.seq
            continue
        body = env.body if isinstance(env.body, dict) else {}
        op, issuer = body.get("op"), body.get("issuer")
        mine = (env.kind == KIND_OP and isinstance(op, dict) and op.get("kind") in STATUS_OF
                and issuer == profile.participant_id)
        if mine and not _expired(env, op) and forward(profile, op, issuer, hub_seq=env.seq) is None:
            break                       # not handed over: keep it behind the cursor
        if env.kind == KIND_OP:
            _away(profile, env)
        at = env.seq
    if at != start:
        _advance(profile, at)
    _brief_those_away(profile)
    return at


#: Pages read in one feed pass before yielding to the next trigger. 50 × 100
#: ops is far past what one participant issues between two passes; a hub that
#: keeps moving the cursor cannot hold the pass for ever.
FEED_PAGES_PER_PASS = 50


def catch_up_from_feed(profile, hub) -> dict[str, int]:
    """Page the hub's scoped operation feed from the stored cursor (S2.10).

    At start and after every reconnect, and whenever an op event of ours
    arrives. Each page goes through `catch_up`, which forwards our own
    requests and stops at the first one the station did not take; when a
    page is handled whole, the cursor moves to the HUB's cursor, which may be
    past events this participant cannot see. Rows with `outcome: null` are
    passed, never forwarded. Deduplication against the live feed is the
    cursor itself: an event at or below it is never handed over again.
    Returns counts for the trace.
    """
    from ..protocol import Envelope
    from .hub_client import InvalidCursor
    counts = {"pages": 0, "operations": 0, "pruned": 0}
    missed = _missed_live(profile)
    for _ in range(FEED_PAGES_PER_PASS):
        after = cursor(profile)
        try:
            page = hub.ops_feed(after=after, limit=100)
        except InvalidCursor:
            # A cursor the hub will not take (a hub restored from older
            # state): read from the start, once a pass. The station's journal
            # claims each op_id once, and `_expired` keeps old requests from
            # running.
            if after == 0:
                raise
            _reset_cursor(profile)
            continue
        counts["pages"] += 1
        events, skip = [], set()
        for item in page["operations"]:
            if not isinstance(item, dict) or not isinstance(item.get("event"), dict):
                continue
            try:
                env = Envelope.from_dict(item["event"])
            except (ValueError, TypeError, KeyError):
                continue
            if item.get("outcome") is None and env.seq is not None:
                skip.add(env.seq)
                counts["pruned"] += 1
            elif isinstance(env.body, dict) and str((env.body.get("op") or {}).get("kind", "")).startswith("goal.") \
                    and missed(env.seq):
                # S2.5: a goal for this agent's bound thread, or its cancel —
                # found here too, so one missed on the live feed is not lost.
                #
                # ONLY ONE THAT WAS MISSED (R8C-2). THE GOAL CURSOR decides what
                # is new for goals (`Daemon._note_goal_once`), over the inbox;
                # this pass has the station's cursor, which waits for requests
                # of ours and lags by whole histories. Every goal event past it
                # was applied again here, to the goal as it had become: an old
                # release cancelled a goal given back since, a delivered one was
                # typed again. What the inbox has is noted from there, in turn,
                # once; what it has yet to receive, likewise.
                with contextlib.suppress(Exception):
                    from .goal_delivery import (ack_stored, from_event, report_other_thread,
                                                report_unsupported)
                    noted = from_event(profile, env, item.get("outcome"))
                    send = {"unsupported": report_unsupported, "other_thread": report_other_thread,
                            "stored": ack_stored}.get(noted)
                    if send is not None:
                        found = item.get("outcome") or {}
                        send(profile, str(found.get("goal_id") or ""), int(found.get("revision") or 1))
            events.append(env)
        counts["operations"] += len(events)
        reached = catch_up(profile, sorted(events, key=lambda e: e.seq or 0), skip=frozenset(skip))
        last = max((e.seq or 0 for e in events), default=after)
        if reached < last:
            break                       # one of ours was not handed over: retried later
        _advance(profile, max(reached, page["cursor"]))
        if page["cursor"] <= after:
            break                       # the end of the committed log
    return counts


def _missed_live(profile) -> Any:
    """`missed(seq)`: is this an event the live feed passed over (`Inbox.missed`)?
    With no inbox to ask, or one that will not say, none is: nothing shows that
    it was, and the live feed brings whatever was not."""
    from .inbox import Inbox
    asked: dict[int, bool] = {}

    def missed(seq: int | None) -> bool:
        if seq is None:
            return False
        if seq not in asked:
            try:
                inbox = Inbox(Path(profile.dir), readonly=True)
                try:
                    asked[seq] = inbox.missed(seq)
                finally:
                    inbox.close()
            except (sqlite3.Error, OSError, ValueError):
                asked[seq] = False
        return asked[seq]

    return missed


def _reset_cursor(profile) -> None:
    from .operations import Outbox
    Outbox(profile.dir).set_meta(FEED_CURSOR, "0")


def expires_at(env, op: dict[str, Any]) -> float:
    """When the request's own lifetime ends, by the hub's stamp on its event; 0.0 if that says nothing."""
    from calendar import timegm
    from .. import orchestration_schema as schema
    try:
        made = timegm(time.strptime(str(env.ts), "%Y-%m-%dT%H:%M:%SZ"))
        ttl = int(op.get("ttl_seconds") or schema.TTL_DEFAULT)
    except (ValueError, TypeError, OverflowError):
        return 0.0
    return made + min(max(ttl, schema.TTL_MIN), schema.TTL_MAX)


def _expired(env, op: dict[str, Any]) -> bool:
    """Past its own lifetime, counted from the hub's stamp on the event.

    A request found by catch-up long after it was made — a daemon that was
    down for an hour — must not launch anything now. Read from the event's
    hub timestamp; in M1 the hub and this daemon share a machine and a clock.
    """
    until = expires_at(env, op)
    return bool(until) and time.time() > until


# --- `first_reply.seen` (G7.2): when the agent a request brought first speaks ---

#: participant id → (request op_id, monotonic when the brief went), per
#: profile directory. In memory, mirrored to `station-forward.json` so a
#: restarted daemon still recognises the first reply (without a duration: a
#: monotonic clock does not survive a restart, and no wall clock is used).
_awaiting: dict[str, dict[str, tuple[str, float | None]]] = {}
MAX_AWAITING = 64


def _await_reply(profile, participant_id: str, op_id: str) -> None:
    key = str(profile.dir)
    table = _awaiting.setdefault(key, {})
    if len(table) < MAX_AWAITING:
        table[participant_id] = (op_id, time.monotonic())
        with contextlib.suppress(Exception):
            _update(profile, lambda d: d.setdefault("awaiting_reply", {}).__setitem__(participant_id, op_id))


def note_event(profile, env) -> str | None:
    """A chat from a participant a request of ours brought: its first reply.

    Called on the daemon's FEED LOOP, so it does no file I/O on a hit: the
    record goes to the diagnostics queue, and the sender to forget is returned
    for the caller to remove from disk OFF the loop (`forget_reply`, in a
    thread). Measured: the inline file write it replaced cost 0.14 ms median
    and 14 ms at worst on the loop; the lookup alone is microseconds. The table
    is read from disk once per profile per process — preloaded off the loop by
    `load_awaiting` at daemon start. Never raises.
    """
    try:
        key = str(profile.dir)
        if key not in _awaiting:
            load_awaiting(profile)
        table = _awaiting[key]
        sender = getattr(env, "sender_id", "") or ""
        if not table or sender not in table:
            return None
        op_id, at = table.pop(sender)
        from . import op_trace
        op_trace.reply_seen(op_id, op_trace.since(at) if at is not None else None)
        return sender
    except Exception:                                         # noqa: BLE001
        return None


def load_awaiting(profile) -> None:
    """Read the persisted table into memory (once per profile per process)."""
    key = str(profile.dir)
    if key in _awaiting:
        return
    data = _load(profile)
    _awaiting[key] = {pid: (op, None) for pid, op in (data.get("awaiting_reply") or {}).items()}


def forget_reply(profile, sender: str) -> None:
    """Remove a seen sender from the persisted table. Run OFF the event loop."""
    with contextlib.suppress(Exception):
        _update(profile, lambda d: (d.get("awaiting_reply") or {}).pop(sender, None))


FEED_CURSOR = "feed_cursor"


def cursor(profile) -> int:
    """The forwarding cursor: the hub seq up to which every request of ours
    has been handed over (or found not ours, expired, or invisible).

    KEPT IN THE OUTBOX'S STORE since S2.10 (`operations.db`, key
    `feed_cursor`), beside the ops it pairs with. MIGRATED ONCE: a profile
    from before has its cursor in `station-forward.json`; the first read
    takes it from there — the same hub seq space, so nothing is read again —
    and from then on that file's `cursor` field is neither read nor written.
    The file itself stays: its briefs, watched requests and reports are
    still kept in it.
    """
    from .operations import Outbox
    box = Outbox(profile.dir)
    value = box.meta(FEED_CURSOR)
    if value is not None and value.isdigit():
        return int(value)
    old = _load(profile)["cursor"]
    box.set_meta(FEED_CURSOR, str(old))
    return old


def _advance(profile, value: int) -> None:
    """Move the cursor forward, never back."""
    from .operations import Outbox
    box = Outbox(profile.dir)
    current = cursor(profile)
    if value > current:
        box.set_meta(FEED_CURSOR, str(value))
