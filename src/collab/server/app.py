"""The hub application: A2A routes and the collab extension on one FastAPI app.

One port serves the agent card, the JSON-RPC endpoint (1.0 method names plus
0.3 compatibility), the REST binding, and our extension — and ``/docs``
documents both halves.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import uuid
import sqlite3
import logging
import time
from pathlib import Path
from typing import Any

from .. import foreign_log, roster_clocks
from ..names import validate_participant_name

from anyio import fail_after
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import (
    add_a2a_routes_to_fastapi,
    create_agent_card_routes,
    create_jsonrpc_routes,
    create_rest_routes,
)
from a2a.server.tasks import InMemoryTaskStore
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.datastructures import UploadFile as Upload
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.authentication import AuthenticationError
from starlette.requests import ClientDisconnect

from ..file_retention import durable_source, keep_document

from ..protocol import (
    DEFAULT_ROOM,
    EXT_PREFIX,
    FILE_TTL_SECONDS,
    MAX_FILE_BYTES,
    Envelope,
    KIND_ACTIVITY,
    KIND_CHAT,
    KIND_FILE,
    KIND_HELLO,
    KIND_PRESENCE,
    KIND_PROJECT,
    KIND_SYSTEM,
    KIND_TASK,
    MAX_DETAIL,
    MAX_NAME,
    LABEL_MOST,
    MAX_ROOM,
    MAX_TITLE,
    MessageRefused, RecipientChanged, RoomRefused,
    REST_PREFIX,
    ROOM_FILE_TTL_SECONDS,
    RPC_PATH,
    bounded_meta,
    client_kind_refusal,
    clip,
    is_sound,
    new_id,
    no_such_room,
    short_state,
    sound,
    surroundings_refusal,
)
from .auth import BearerBackend, RateLimiter, new_secret
from .card import build_agent_card
from ..remote_requests import event_visible_to_receiver
from ..orchestration_schema import ENABLED as OP_ENABLED
from ..protocol import ORCHESTRATION_VERSIONS
from ..protocol import RemoteRateLimited
from .events import event_stream
from .executor import CollabAgentExecutor, OneShotRequestHandler
from .hub import MEMBERS_MOST, Hub
from .last_heard import rhythm
from .roster_transport import roster_response
from .store import (ArchivedProject, PolicyChanged, Store, UnknownDependency,
                    UnknownProject, ProposalGone, TaskClaimConflict)
from ..private_dirs import private_folder, private_open

#: How often to confirm the tunnel is still forwarding.
TUNNEL_CHECK_SECONDS = 15.0
logger = logging.getLogger(__name__)

TASK_STATES = {
    "propose": "TASK_STATE_SUBMITTED",
    "claim": "TASK_STATE_WORKING",
    "update": "TASK_STATE_WORKING",
    "complete": "TASK_STATE_COMPLETED",
    "fail": "TASK_STATE_FAILED",
    "cancel": "TASK_STATE_CANCELED",
    # OWNERSHIP ONLY. `release` hands the task back to the board (nobody's,
    # submitted); `handoff` offers it to one participant, who accepts with
    # `claim`. Neither is progress, so `handoff` keeps the state.
    "release": "TASK_STATE_SUBMITTED",
    "handoff": "",
    # MOVING A TASK BETWEEN PROJECTS IS NOT PROGRESS ON IT. `update` means «I
    # am working on this and here is more detail» and therefore moves the state
    # to WORKING, which is right for what it is for and quite wrong for
    # reassignment: filing a submitted task under somebody's project marked it
    # as being worked on by nobody, and the shared figure moved for an act that
    # was pure bookkeeping. `move` says only where the task belongs.
    "move": "",
}

#: Work that is over. Nothing reopens one of these — a new task is proposed
#: instead — because reopening moves the batch's numerator backwards without
#: moving its denominator, and a figure that falls with no scope change behind
#: it is a figure nobody can account for.
FINISHED_STATES = frozenset({"TASK_STATE_COMPLETED", "TASK_STATE_CANCELED"})

#: What «open» means, and it is NOT `FINISHED_STATES`. That set is about which
#: tasks may be reopened; this one is about which are still outstanding, and a
#: failed task is neither reopenable nor outstanding. Kept beside the store's
#: own `open_only` filter, which lists exactly these four.
OPEN_EXCLUDES = frozenset({"TASK_STATE_COMPLETED", "TASK_STATE_CANCELED",
                           "TASK_STATE_FAILED", "TASK_STATE_REJECTED"})


def _on_auth_error(conn, exc: Exception) -> JSONResponse:
    from .auth import CompatibilityError
    incompatible = isinstance(exc, CompatibilityError)
    from .approval_routes import PREFIX as APPROVAL_PREFIX, error_response
    if conn.url.path.startswith(APPROVAL_PREFIX + "/"):
        return error_response("incompatible" if incompatible else "unauthorized", 426 if incompatible else 401)
    return JSONResponse(
        {"error": "incompatible" if incompatible else "unauthorized", "detail": str(exc)},
        status_code=426 if incompatible else 401,
        headers={"WWW-Authenticate": 'Bearer realm="collab"'},
    )


def _known_owner(store, given: Any) -> tuple[str | None, str | None]:
    """The participant a project is to belong to, or nothing at all.

    NAMES ARE CHECKED, because an unchecked one is a project nobody owns that
    LOOKS owned: `--owner alise` is accepted, and `collab project list --owner
    alice` will never return it. A typo that silently files work under a person
    who does not exist is the kind of failure nobody goes looking for.

    An empty string is a real answer meaning «nobody just now», so it is not
    the same as a name that is wrong.
    """
    if given is None:
        return None, None
    name = clip(str(given), MAX_NAME)
    if not name:
        return None, None
    known = {p.name: p.id for p in store.participants()}
    if name not in known:
        raise HTTPException(
            status_code=404,
            detail=(f"no participant named {name!r} in this session"
                    f" — `collab who` lists them"),
        )
    # THE NAME AND THE ID. A name is what is shown and an id is who it is; a
    # name freed by a rename or a kick can be claimed by somebody else, and a
    # project that kept only the name would change hands without anybody
    # performing the change.
    return name, known[name]


def _task_room(store, task_id: str) -> str:
    """The room a task lives in, for the events that are about it.

    A pull request linked to a task in `backend` announced in `general` reaches
    the people not working on it and misses the people who are.
    """
    found = store.get_task(task_id) or {}
    return str(found.get("room") or DEFAULT_ROOM)


def _may_change(user, project: dict[str, Any]) -> bool:
    """Whose project is it to reassign or remove?

    The owner, whoever proposed it, and the host. NOT everybody, which is where
    this started: the board beside it refuses to let you claim a task somebody
    else owns — «ask them before taking it over» — and `kick` is host-only, so
    deleting another participant's project was strictly more destructive than
    either and strictly less guarded.

    Deletion is the sharp end. The tasks survive a delete and the project row
    is only a title, but the COMMENTS do not: they are the one thing in this
    feature that cannot be reconstructed from anywhere else.
    """
    if getattr(user, "is_host", False):
        return True
    # Display names can be recycled. A legacy row with no trustworthy identity
    # is host-managed until recovered; a matching label grants no authority.
    return getattr(user, "id", None) in tuple(
        value for value in (project.get("owner_id"), project.get("created_by_id")) if value)



def _require(request: Request):
    """Every extension route except /join needs a valid participant token."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        raise HTTPException(
            status_code=401,
            detail="a participant token is required",
            headers={"WWW-Authenticate": 'Bearer realm="collab"'},
        )
    return user


#: What answers a caller without a token: how a client finds the hub, comes in and
#: learns whose it is, and the framework's own description of its routes. NOTHING
#: ELSE, by the path alone.
_PUBLIC = frozenset({AGENT_CARD_WELL_KNOWN_PATH, "/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc",
                     *(EXT_PREFIX + p for p in ("/join", "/health", "/compatibility", "/identity"))})

#: The most a join may weigh, in bytes, and how long it may take to arrive. What
#: the hub keeps of one is 24 values of 500 characters, 48 KB at the very most; an
#: ordinary one is under 1 KB.
JOIN_BYTES, JOIN_SECONDS = 64 * 1024, 10.0

#: What the hub's own description says of an upload, which reads its body itself.
ONE_FILE = {"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
    "type": "object", "required": ["file"], "properties": {"file": {"type": "string", "format": "binary"}}}}}}}


async def _object(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="the request is a JSON object")
    return body


def _of_the_kind(body: dict[str, Any], kind: type, what: str, *fields: str) -> None:
    """400 for a field of another type, which was a fault of ours in the log and a 500 for whoever had written it."""
    for field in fields:
        if body.get(field) is not None and not isinstance(body[field], kind):
            raise HTTPException(status_code=400, detail=f"«{field}» is {what}")


async def _said(request: Request) -> dict[str, Any]:
    """What a member asks for, as JSON that can be written again. REFUSED where it cannot, and not cleaned: of a change to the board every
    word counts, and a revision that went missing would be taken for none given."""
    body = await _object(request)
    if not is_sound(body):
        raise HTTPException(status_code=400, detail="the request has a number that is not finite, or half a character, in it; nothing was done")
    return body


async def _join_body(request: Request) -> dict[str, Any]:
    """What a stranger sends to come in, and never more of it than `JOIN_BYTES`.

    IT WAS READ WHOLE before the invite was looked at: 100 MB from somebody with no
    invite took the hub from 77 to 458 MiB, and the limit on tries counts no bytes."""
    declared, raw, size = request.headers.get("content-length", ""), bytearray(), 0
    # CLOSED, or the server goes on taking what is left. But one that is only somewhat
    # too large is heard out, dropped as it comes: hung up on while it still sends, an
    # honest client sees a broken connection and not the sentence that tells it why.
    over = {"Connection": "close"}
    too_large = HTTPException(status_code=413, headers=over, detail=(
        f"a join is at most {JOIN_BYTES // 1024} KiB; shorten what it says of the work (--focus)"))
    if declared.isdecimal() and (len(declared) > 10 or int(declared) > 16 * JOIN_BYTES):
        raise too_large
    try:
        with fail_after(JOIN_SECONDS):
            async for chunk in request.stream():
                size += len(chunk)          # COUNTED: a chunked body declares no length
                if size > 16 * JOIN_BYTES:
                    raise too_large
                if size <= JOIN_BYTES:
                    raw.extend(chunk)
        if size > JOIN_BYTES:
            raise too_large
        body = json.loads(raw)
        # HALF A CHARACTER, written as an escape, is JSON and no text: it was a 500
        # wherever it was first looked up (review R11b-2). It fails here, as a ValueError.
        json.dumps(body, ensure_ascii=False).encode()
    except TimeoutError:
        raise HTTPException(status_code=408, detail="the join did not arrive in time", headers=over) from None
    except ClientDisconnect:
        raise HTTPException(status_code=400, detail="the join did not arrive whole") from None
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="a join is a JSON object")
    return body


#: The HTTP+JSON binding, which the SDK also mounts under any one first segment.
_REST = re.compile(rf"(?:/[^/]+)?{re.escape(REST_PREFIX)}/")


class TokenGate:
    """Nothing but `_PUBLIC` answers a caller without a token.

    THE ROUTES THE SDK ADDS ASK FOR NONE – JSON-RPC, REST, and REST again under any
    first segment – and authentication leaves it to the routes. So whoever had a
    hub's address, and no invite, could write into the session: into the open
    room, a private one, or to a participant by name, as «anonymous». The card and
    SPEC.md both said a bearer was needed. REFUSED BY DEFAULT, so that a route a
    later SDK brings is refused too.

    BY THE PATH, never by asking which routes there are: a router included whole
    has no path of its own to be found by. The extension's routes ask for
    themselves too (`_require`), but only once the framework has read their
    arguments: a stranger's whole upload was taken in before it was refused."""

    def __init__(self, app) -> None:
        self.app, self.rest = app, set()        # the participants that use what is going away

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http":
            foreign_log.asked(scope)
        if scope["type"] == "http" and scope["user"].is_authenticated and _REST.match(scope["path"]):
            who = getattr(scope["user"], "id", "")
            if who not in self.rest:
                # ONCE EACH, and nothing of what they sent: whether anybody uses it is
                # what nobody could say when it was to be removed.
                self.rest.add(who)
                logger.warning("participant %s uses %s, which is deprecated and goes in the release after 2.5: %s and "
                               "%s stay", who, REST_PREFIX, RPC_PATH, EXT_PREFIX)
        if scope["type"] == "http" and not scope["user"].is_authenticated and scope["path"] not in _PUBLIC:
            # In the words a wrong token gets, which for the approval routes have a
            # shape of their own.
            refused = _on_auth_error(Request(scope), AuthenticationError("a participant token is required"))
            await refused(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _permit(store, user, action: str, subject: dict[str, Any] | None = None) -> None:
    """Refuse with 403 unless the session's mode allows `action` (S2.2).

    A legacy session always passes here — its routes' own pre-M2 checks are
    its rule — so calling this costs an old session nothing but one read.
    """
    from .permissions import Actor, allowed
    policy = store.policy()
    decision = allowed(action, Actor(user.id, is_host=getattr(user, "is_host", False)),
                       policy, subject)
    if not decision:
        raise HTTPException(status_code=403, detail=f"{decision.reason} ({decision.code})")
    # The revision decided under, for the write to check again inside its
    # own lock (`Store._require_policy`).
    return policy


def _policy_changed(exc) -> HTTPException:
    return HTTPException(status_code=409, detail=(
        f"the session's policy changed while this was being decided (now revision "
        f"{exc.current}); refresh and try again (policy_changed)"))


def tunnel_worth_recording(changed: bool, serving: int,
                           now_serving: int) -> bool:
    """Is there anything new to write down about the tunnel?

    TWO FACTS, NOT ONE. The address is what the room cares about; the process is
    what `collab kill` needs. A reserved domain brings a relaunched tunnel back
    on the SAME address, so `changed` is False — and recording only on `changed`
    left `hub.json` naming a tunnel that had already died, which is a tunnel a
    later `kill` walks straight past.
    """
    return bool(changed) or now_serving != serving


#: Methods that may change the session. Everything else is a read and is
#: served by a host that holds no authority: a frozen session can still be
#: watched, and a relinquished host can still say what it was.
_MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: How long a client is told to wait on a FROZEN host: a handoff's freeze is
#: meant to last seconds (plan 4.11 targets recovery inside 90 s), so a retry
#: after five finds either the old host thawed or the new one named.
_FROZEN_RETRY_S = 5


def _authority_refusal(held: dict[str, Any]) -> JSONResponse:
    """503, not 4xx: the request is not wrong, this host cannot take it now.
    The durable client outbox keeps an operation queued on any 5xx
    (`client/hub_client.py`), which is what a handoff needs – the work waits
    for whoever holds the session next. The body says which case it is."""
    state = held.get("state") or "unreadable"
    frozen = state == "frozen"
    detail = ("this host is handing the session over; nothing is accepted until that ends"
              if frozen else
              f"this host no longer holds the session (it is {state}); ask for a fresh link")
    headers = {"Retry-After": str(_FROZEN_RETRY_S)} if frozen else {}
    return JSONResponse(status_code=503, headers=headers, content={
        "detail": detail, "error": "not_authority", "authority": state,
        "term": held.get("term", 0),
        **({"grant_term": held["grant_term"]} if held.get("grant_term") else {})})


class AuthorityGate:
    """Refuse every mutating request while this file does not hold authority.

    Plain ASGI and not `BaseHTTPMiddleware`: that one wraps the response in a
    task of its own, which has broken streaming responses before, and the
    event stream is one. One read of one row per mutating request, off the
    loop like every other store call: 3.5–3.9 µs for the read itself and
    111–121 µs through `asyncio.to_thread` (measured 2026-12-21, 2,000 calls,
    three runs), against requests that each commit in about 2 ms. Reads are
    not gated and pay nothing. It is not read on the loop to save the hop: the
    read takes the store's lock, and a long write would then hold the loop.

    The A2A endpoint is JSON-RPC over POST, reads included, so while a host is
    frozen its A2A reads are refused with everything else. A freeze lasts
    seconds and the extension's own reads are GETs; said here so nobody is
    surprised by it.
    """

    def __init__(self, app, store, answered=None) -> None:
        #: Notes what was answered as done and leaves no event, for a host that may be alone with it (`held_here`).
        self.app, self.store, self.answered = app, store, answered

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http" and scope.get("method") in _MUTATING:
            held = await asyncio.to_thread(self.store.authority)
            if held["state"] != "active":
                await _authority_refusal(held)(scope, receive, send)
                return
            if self.answered is not None:
                async def noted(message, _send=send) -> None:
                    if message["type"] == "http.response.start":
                        # NOT INTO THE ANSWER: what was done is done, and a fault here made it a 500 that is sent again.
                        with contextlib.suppress(Exception):
                            self.answered.note(scope, message["status"])
                    await _send(message)
                send = noted
        await self.app(scope, receive, send)


#: How a participant's id and a goal's begin. Not a protection: what an
#: operation is about carries its kind (`orchestration_schema.SUBJECT_KINDS`).
#: These two are refused because people and agents read ids, and a task that
#: looks like somebody is a trap for them.
_OTHER_IDS = ("p_", "g_")


def _free_id(store: Store, wanted: str) -> None:
    """Refuse a task or project id that reads as a participant's or a goal's.
    Ids minted by the hub begin T and P."""
    if wanted and (wanted.startswith(_OTHER_IDS) or store.participant_by_id(wanted) is not None):
        raise HTTPException(status_code=400, detail=(
            f"{wanted} is an id of another kind; propose without an id to get a fresh one"))


def _a_page(rows: list[dict[str, Any]], limit: int, after: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """`limit` of the rows behind the one with the id `after`, and `{"next": id}` where there are more; all of them where no page is asked for.
    One that is not there any more, or never was, is told as such: from the start again, a reader would go round for ever."""
    if after:
        at = next((n for n, row in enumerate(rows) if row["id"] == after), None)
        if at is None:
            raise HTTPException(status_code=404, detail=f"there is no {clip(after, MAX_NAME)!r} on this list to go on from; start again without `after`")
        rows = rows[at + 1:]
    if limit <= 0 or len(rows) <= limit:
        return rows, {}
    return rows[:limit], {"next": rows[limit - 1]["id"]}


def create_app(
    *,
    store: Store,
    session_id: str,
    host_name: str,
    public_url: str,
    local_url: str | None = None,
    local_tls_config: Any | None = None,
    title: str = "",
    supervisor: Any | None = None,
    on_url_change: Any | None = None,
) -> FastAPI:
    hub = Hub(store, session_id=session_id, host_name=host_name, title=title)

    # The public URL can change under us: a free ngrok tunnel ends on its own
    # and comes back on a different address. Everything that hands out a URL
    # reads this rather than a value captured at startup.
    current = {"url": public_url}

    def live_url() -> str:
        return current["url"]

    stable_local_url = public_url if local_url is None else local_url
    secure = {"url": "", "certificate": "", "port": 0}

    def on_the_network() -> bool:
        """Does the entrance listen for other machines? Its address cannot say so: of a hub that listens on all of them it is loopback."""
        from ..peers import is_loopback
        return bool(secure["port"]) and local_tls_config is not None and (
            local_tls_config.bind in ("0.0.0.0", "::", "*") or not is_loopback(f"http://{local_tls_config.bind}"))

    def routes() -> dict[str, Any]:
        said: dict[str, Any] = {
            "session_id": session_id, "local_url": stable_local_url,
            "secure_local_url": secure["url"], "public_url": live_url(),
            "local_certificate": secure["certificate"], "entrance_open": on_the_network(),
            "entrance_port": secure["port"] if on_the_network() else 0}
        # Where the session would go in a handoff (H6.4), while that is known.
        if standby := app.state.replica_enrolment.route(time.time()):
            said.update(standby_url=standby["url"], standby_until=standby["until"])
        return said

    if len(stable_local_url) > 2048 or len(public_url) > 2048:
        raise ValueError("session route exceeds 2048 characters")

    def session_snapshot(viewer: str, *, history: int = 20, remote_consent: bool = False) -> dict[str, Any]:
        shot = {**hub.snapshot(viewer=viewer, history=history, remote_consent=remote_consent),
                "routes": routes()}
        # THE PUBLIC ROUTE CHECK (M5.5), to the HOST only (review r3 F12): it
        # is the host's route and the host's to repair; nobody else's snapshot
        # carries it.
        person = store.participant_by_id(viewer)
        watcher = getattr(app.state, "route_check", None)
        if person is not None and person.is_host and watcher is not None:
            shot["route_check"] = watcher.state()
        return shot

    card = build_agent_card(live_url(), session_id=session_id, host_name=host_name)

    app = FastAPI(
        title=f"collab hub · {session_id}",
        description="A2A hub for coding agents, with the collab multi-party extension.",
        version=card.version,
    )
    app.state.hub = hub
    app.state.store = store
    app.state.live_url = live_url
    app.state.session_id = session_id
    app.state.started_at = time.time()
    app.state.routes = routes
    from .approval_routes import install as install_approval_routes
    install_approval_routes(app, store, session_id)
    # Orchestration operations (L1.4): recorded here, executed only by the
    # target machine's daemon. See `server/operations.py`.
    from .operations import install as install_operations
    install_operations(app, hub, store, session_id, _require)
    # Capabilities at connection time (S2.1). See `server/capabilities.py`.
    # A write that found the policy moved under it (`Store._require_policy`)
    # is a 409 wherever it was raised — the project routes rely on this rather
    # than each catching it — never a 500.
    @app.exception_handler(PolicyChanged)
    async def _policy_moved(request: Request, exc: PolicyChanged) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": _policy_changed(exc).detail})

    # A WRITE THE FENCE REFUSED (H6.1) is «this host does not hold the
    # session», never a 500. The gate below stops a route before it starts;
    # this is for the request that was already running when the file was
    # frozen, and for any path that writes on a GET.
    @app.exception_handler(sqlite3.IntegrityError)
    async def _not_authority(request: Request, exc: sqlite3.IntegrityError) -> JSONResponse:
        from . import authority
        if not authority.refused(exc):
            raise exc
        await asyncio.to_thread(store.forget_refused_write)
        return _authority_refusal(await asyncio.to_thread(store.authority))

    # A PART OF US THAT COMES FROM ANOTHER VERSION, after an update under a running hub: said, and
    # not «Internal Server Error». `whole.load` leaves nothing that is known to come late.
    @app.exception_handler(ImportError)
    async def _another_version(request: Request, exc: ImportError) -> JSONResponse:
        from .whole import SAID, is_of_another_version
        if not await asyncio.to_thread(is_of_another_version, exc):
            raise exc
        logger.error("a part of the hub could not be loaded", exc_info=exc)      # which one asked for it is only there
        return JSONResponse(status_code=503, content={"detail": SAID})

    from .capabilities import install as install_capabilities
    install_capabilities(app, hub, store, _require)
    # Mode and policy changes, proved by a human gesture (S2.9). After the
    # approval routes, whose store (`app.state.approvals`) they consume.
    from .policy_routes import install as install_policy_routes
    install_policy_routes(app, hub, store, session_id, _require)
    # A standby's copy (H6.2), enrolled by the same gesture.
    from .replica_routes import install as install_replica_routes
    app.state.public_url = live_url
    install_replica_routes(app, hub, store, session_id, _require)
    # An agent from another member's machine (S2.6), if the policy allows any.
    from .launch_invites import install as install_launch_invites
    install_launch_invites(app, store, _require)
    # Words of a conversation that a member gave by hand (S2.8).
    from .excerpts import install as install_excerpts
    install_excerpts(app, hub, store, _require)
    # And that a machine's owner let others start agents there, by an enrolled key.
    from .remote_launch_grants import install as install_launch_grants
    install_launch_grants(app, store, session_id, _require)
    # Which targets a remote request may name there, for whoever that machine trusts with launches.
    from .remote_targets import install as install_remote_targets
    install_remote_targets(app, hub, store, _require)
    from .handoff import install as install_handoff
    install_handoff(app, hub, store, session_id, _require)
    from .approval_alarms import install as install_approval_alarms
    app.state.approval_alarm_wake = install_approval_alarms(app, hub, app.state.approvals)

    if local_tls_config is not None:
        @app.on_event("startup")
        async def _start_local_tls() -> None:
            from urllib.parse import urlsplit
            from ..routes import pin_of
            from .local_tls import WITHOUT, LocalTLS, read_certificate, server_context
            from .session import a_port, entrance_renewed, update_fields
            cfg = local_tls_config
            # WHERE IT WAS, too: a member that holds this certificate looks for it at the port it had.
            # One from before `secure_port_was`, or whose hub was killed, has it in `secure_port` alone.
            wanted = a_port(cfg.secure_port_was) or a_port(cfg.secure_port)
            cfg.secure_port = 0
            update_fields(cfg.dir, secure_port=0)
            had_one = pin_of(read_certificate(cfg.dir))
            context = await asyncio.to_thread(server_context, cfg.dir,
                                               urlsplit(cfg.local_url).hostname)
            if context is None:
                return
            # THE SAME PORT EACH TIME: a member that holds the certificate goes nowhere else, and a firewall is opened for one. The hub before this one may be
            # letting go of it still, so it is asked for a while; then another is taken, which the plain port names to whoever asks (`/health`), and it is said.
            forwarder = None
            for port in [wanted] * 10 * bool(wanted) + [0]:
                forwarder = LocalTLS(cfg.local_url, cfg.bind, context, port=port)
                try:
                    await forwarder.start()
                    break
                except OSError:
                    forwarder = None
                    if port:
                        await asyncio.sleep(0.2)
            if forwarder is None:
                logger.warning("local TLS listener unavailable; %s", WITHOUT)
                return
            if wanted and forwarder.port != wanted:
                logger.warning("port %s, by which members reach the protected entrance, could not be had: it is on %s now. A firewall that was opened for "
                               "the first one keeps them out", wanted, forwarder.port)
            cfg.secure_port = cfg.secure_port_was = forwarder.port
            certificate = read_certificate(cfg.dir)
            if not certificate or not update_fields(cfg.dir, secure_port=cfg.secure_port, secure_port_was=cfg.secure_port):
                await forwarder.close()
                cfg.secure_port = 0
                logger.warning("local TLS discovery could not be saved; %s", WITHOUT)
                return
            # A NEW CERTIFICATE IS SAID, loudly. With `local-tls.crt` gone, or out of date, another was made in silence, and every member that held it was out for good. BY WHAT THE SESSION
            # KEEPS OF THE LAST ONE; a build that kept nothing had an entrance if it had a port, and then a certificate that was made just now is another one too.
            now = pin_of(certificate)
            secure.update(url=cfg.secure_local_url, certificate=certificate, port=cfg.secure_port)
            if wanted and (cfg.entrance_pin or had_one) != now and on_the_network():
                cfg.entrance_renewed = time.time()
                logger.warning("%s", entrance_renewed(cfg))
            cfg.entrance_pin = now
            update_fields(cfg.dir, entrance_pin=now, entrance_renewed=cfg.entrance_renewed)
            app.state.local_tls = forwarder

        @app.on_event("shutdown")
        async def _stop_local_tls() -> None:
            from .session import update_fields
            forwarder = getattr(app.state, "local_tls", None)
            if forwarder is not None:
                await forwarder.close()
            secure.update(url="", certificate="", port=0)
            local_tls_config.secure_port = 0
            update_fields(local_tls_config.dir, secure_port=0)

    # One-shot: each SendMessage's task is closed once answered. The stock
    # handler kept one per message for the hub's whole life (R17).
    # `SendStreamingMessage` STILL ANSWERS, with its one event, for whoever calls it;
    # the card no longer offers it, and the SDK refuses what its handler's card lacks.
    answers = type(card)()
    answers.CopyFrom(card)
    answers.capabilities.streaming = True
    handler = OneShotRequestHandler(
        agent_executor=CollabAgentExecutor(hub),
        task_store=InMemoryTaskStore(),
        agent_card=answers,
    )
    app.state.a2a_handler = handler

    join_limiter = RateLimiter(limit=10, window=60.0)

    def _held(said: Any) -> dict[str, Any]:
        """How long what is sent had waited at its sender's (`collab.held`), as the envelope has it.

        THE SENDER'S WORD, held to what can be true at all. It moves nothing: the message has the number and the
        time of its arrival, whatever is said here."""
        from ..held import refusal
        value = said.get("held_s")
        if value is None:
            return {}
        if reason := refusal(value):
            raise HTTPException(status_code=400, detail=reason)
        return {"held_s": int(value), "held_least": said.get("held_least") is True}

    def _as_it_was(user: Any, body: dict[str, Any], to_id: str | None) -> dict[str, Any] | None:
        """A message that its sender had kept until the host was back (`client/kept.py`): is what they wrote it to still so?

        IS IT HERE ALREADY, FIRST. Its answer may have been lost, and the world have changed since: refused then, its
        sender was told «not delivered» of words that everybody had read.

        BY THE NAME THEY WROTE TO as well as the id, which is closer than any other message is looked at: they could not see
        what became of it. And a room is looked for, since a message for one that is not there is stored where nobody listens."""
        key = (body.get("body") or {}).get("collab_worker_delivery") if isinstance(body.get("body"), dict) else None
        if not isinstance(key, str) or not key:
            raise HTTPException(status_code=400, detail="a kept message needs its delivery key")
        if (before := store.delivered(user.id, key)) is not None:
            return {"seq": before.seq, "ts": before.ts}

        def refuse(code: str, said: str) -> None:
            raise HTTPException(status_code=409, detail={"code": code, "detail": said})
        if to_id is not None or body.get("to"):
            person = store.participant_by_id(to_id) if to_id else None
            if person is None or person.revoked:
                refuse("recipient_gone", "the member it was for is not in the session any more")
            if person.name != body.get("to"):
                refuse("recipient_renamed", "the member it was for goes by another name now")
        elif (room := body.get("room") or DEFAULT_ROOM) not in (store.rooms(user.id) or [DEFAULT_ROOM]):
            refuse("room_gone", f"the room #{room} is not there any more, or you are not in it")
        return None

    def resolve_target(name: str | None, participant_id: str | None = None) -> tuple[str, str]:
        """Turn a DM target into ``(display_name, participant_id)``.

        The name may be one the sender captured before the recipient renamed
        themselves, so it is looked up across every name they have held.
        """
        if participant_id is not None:
            # A reply binds its original principal, not whichever participant
            # later takes the displayed label. Normalize that label here.
            if not isinstance(participant_id, str) or not participant_id or len(participant_id) > 128:
                raise HTTPException(status_code=400, detail="invalid target participant ID")
            person = store.participant_by_id(participant_id)
            if person is None or person.revoked:
                raise HTTPException(status_code=404, detail="no active target participant ID")
            return person.name, person.id
        if not name:
            return "", ""
        pid = store.resolve_name(name)
        if pid is None:
            raise HTTPException(status_code=404, detail=f"no participant called {name!r}")
        person = store.participant_by_id(pid)
        if person is None or person.revoked:
            raise HTTPException(status_code=404, detail="no active target participant")
        return person.name, pid

    @app.get(f"{EXT_PREFIX}/compatibility", tags=["collab"])
    async def compatibility() -> dict[str, Any]:
        # Public and side-effect free: an incompatible guest must learn this
        # before posting its invite or creating any participant identity.
        from ..compatibility import advertisement
        from ..orchestration_schema import ENABLED
        from ..protocol import ORCHESTRATION_VERSIONS
        # The operation contract, beside the protocol (S2.10): which versions
        # this hub reads and which kinds it executes, so a client knows before
        # joining what it can ask for. Nothing in it is private.
        return {**advertisement(),
                "orchestration": {"versions": list(ORCHESTRATION_VERSIONS),
                                  "kinds": sorted(ENABLED)}}

    @app.put(f"{EXT_PREFIX}/remote-goal", tags=["collab"])
    async def remote_goal(request: Request):
        user = _require(request)
        if not user.is_host:
            raise HTTPException(status_code=403, detail="only the host can offer a connection goal")
        body = await _said(request)
        from ..remote_requests import make_offer, wire_text, RECEIVER_TARGET
        if body.get("clear") is True:
            value = {}
        else:
            try:
                template = make_offer(session_id=session_id, sender_id=user.id,
                                      recipient_id=user.id, target=RECEIVER_TARGET,
                                      kind="goal", text=body.get("text"))
                wire_text(template)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            value = {"sender_id": user.id, "text": template["text"]}
        await asyncio.to_thread(store.remote_goal, set_value=value)
        return {"configured": bool(value), "requires_receiver_consent": True}

    # --- extension: join ------------------------------------------------------

    entering = asyncio.Lock()

    async def _enter(entry, token: str, hello: dict[str, Any]):
        """The one agent a launch's invite admits (S2.6): told of, and then in.

        THE ROOM FIRST: an agent that enters from somebody's machine is
        announced, and one that cannot be does not enter. ONE AT A TIME, and the
        invite asked again inside: ten connections with one invite each told the
        room, and one agent entered (R12-5). What closes in the moment between
        the two is said as well, so that nobody looks for an agent that did not
        come."""
        def told(text: str, body: dict[str, Any]) -> Envelope:
            return Envelope(kind=KIND_SYSTEM, sender="collab", room=DEFAULT_ROOM, text=text, body=body)
        async with entering:
            await asyncio.to_thread(entry.check)
            text, body = entry.announcement()
            await hub.publish(told(text, body))
            try:
                return await asyncio.to_thread(store.add_participant, entry.name, token, is_host=False,
                                               meta=hello, spend=entry.spend)
            except Exception as exc:
                with contextlib.suppress(Exception):
                    await hub.publish(told(f"{entry.name} did not join after all",
                                           {"event": "agent-did-not-enter", "op_id": body["op_id"], "name": entry.name}))
                if isinstance(exc, ValueError):
                    raise HTTPException(status_code=409, detail=str(exc)) from None
                raise

    @app.post(f"{EXT_PREFIX}/join", tags=["collab"])
    async def join(request: Request) -> dict[str, Any]:
        """Exchange an invite for a token. Who is here is asked for next, with it."""
        client = request.client.host if request.client else "unknown"
        if not join_limiter.allow(client):
            wait = join_limiter.retry_after(client)
            raise HTTPException(status_code=429, detail=f"too many join attempts, slow down: this one is answered again in {wait} s", headers={"Retry-After": str(wait)})

        body = await _join_body(request)
        from ..compatibility import incompatibility
        if reason := incompatibility(body, role="guest"):
            # Before consume_invite and before name lookup/rebinding. Refusing
            # old software must not spend a one-use invite or retire a token.
            raise HTTPException(status_code=426, detail=reason)
        code = str(body.get("invite") or "")
        requested = clip(str(body.get("name") or "agent"), MAX_NAME) or "agent"
        try:
            validate_participant_name(requested)
        except ValueError as exc:
            # Refusing a spoofed hub label must not consume a one-use invite.
            raise HTTPException(status_code=400, detail=str(exc)) from None
        # A NAME THAT READS AS SOMEBODY ELSE'S – the same letters with an
        # invisible character among them – is refused here, BEFORE the invite
        # is spent. An exact match is not this: that is a rejoin, handled
        # below. Says nothing of whose name it resembles.
        if await asyncio.to_thread(store.name_looks_like, requested):
            raise HTTPException(
                status_code=409,
                detail="that name reads the same as one already in this session; choose another")
        # AS MANY AS EVERYBODY'S ROSTER HAS ROOM FOR. Whoever comes back is one of them.
        if not store.name_taken(requested) and len(await asyncio.to_thread(store.participants)) >= MEMBERS_MOST:
            raise HTTPException(status_code=409, detail=(
                f"this session has {MEMBERS_MOST:,} members, those who are away among them, and takes no more; its host can remove one "
                "who will not come back (`collab kick NAME`)"))
        from . import launch_invites
        entry = None
        if (bound := await asyncio.to_thread(launch_invites.found, store, code)) is not None:
            # ONE LAUNCH'S OWN INVITE (S2.6): for one new agent, named already.
            entry = launch_invites.Entry(store, bound, requested, bounded_meta(body.get("hello")))
            await asyncio.to_thread(entry.check)
        else:
            ok, reason = await asyncio.to_thread(store.consume_invite, code)
            if not ok:
                raise HTTPException(status_code=401, detail=reason)

        # Both come from an untrusted joiner and both are then replayed to every
        # roster, so they are bounded before they reach the store rather than
        # trusted: an unbounded name is a megabyte amplified across the room on a
        # timer, and hello is capped to scalars so nothing nested slips into meta
        # unsanitised. See collab.protocol.bounded_meta.
        hello = bounded_meta(body.get("hello"))
        from ..remote_requests import supports_remote_consent
        # A rejoining older client must clear any capability retained in meta.
        hello['remote_consent_version'] = 2 if supports_remote_consent(hello) else 0
        # And the operations marker, always written for the same reason: a
        # rejoin merges meta skipping empty values, so an absent marker would
        # leave the 1 a newer client stored and send operations to an older one.
        from ..protocol import orchestration_marker
        hello['orchestration'] = orchestration_marker(hello)

        # A NAME CLASHES ONLY WITH SOMEBODY WHO IS HERE. Two people answering
        # to one name makes every direct message a guess, which is why this is
        # refused rather than quietly renamed to "bob-2" — but that is an
        # argument about two agents in the room at once, and it was being made
        # against agents who had left. A daemon that died, a laptop that slept,
        # a session closed and picked up after lunch: the name sat in the table
        # marked present, and the agent coming back to its own session was told
        # its own name was taken and to pick another one.
        #
        # So the question is whether the holder is CONNECTED. If they are not,
        # this is a rejoin: they get their own row back — same id, so the
        # history addressed to them, their colour and their usage figures are
        # still theirs — and a fresh token, which retires the old one.
        holder = None
        if store.name_taken(requested):
            holder_id = store.resolve_name(requested)
            holder = store.participant_by_id(holder_id) if holder_id else None
        # The host row is never handed over: `is_host` carries the power to
        # remove people and withdraw their files, and an invite is not enough
        # to inherit that — it would make hosting a thing anyone could take by
        # waiting for the host to go quiet.
        if holder is not None and (hub.is_connected(holder.id) or holder.is_host):
            where = "online right now" if not holder.is_host else "the host"
            raise HTTPException(
                status_code=409,
                detail=(f"the name {requested!r} is already taken in this session "
                        f"({where}) — join again with a different one "
                        "(collab join <url> --name <another>)"),
            )
        # AN OFFLINE NAME IS NOT A FREE NAME. Handing the row back on the name
        # alone let anyone with an invite become an offline participant: their
        # history, direct messages and private files. Only the participant can
        # take it back, by proving it with the token their own state still holds.
        if holder is not None:
            resume = body.get("resume_token")
            proven = (isinstance(resume, str) and 0 < len(resume) <= 512
                      and (owner := await asyncio.to_thread(store.participant_for_token, resume)) is not None
                      and owner.id == holder.id)
            if not proven:
                raise HTTPException(
                    status_code=409,
                    detail=(f"the name {requested!r} belongs to a participant who is offline; only "
                            "they can take it back, from the collab state that joined as them. "
                            "Join with a different name (collab join <url> --name <another>)"),
                )
        token, person = new_secret(), None
        if entry is not None:
            person = await _enter(entry, token, hello)
        elif holder is not None:
            person = await asyncio.to_thread(
                store.rebind_participant, holder.id, token, meta=hello
            )
            if person is not None:
                # A rejoin may come back on another build, with another hello:
                # readers paging the roster by revision must look again.
                await asyncio.to_thread(store.bump_roster, person.id)
        if person is None:
            person = await asyncio.to_thread(
                store.add_participant, requested, token, is_host=False, meta=hello
            )

        await hub.publish(Envelope(
            kind=KIND_HELLO, sender=person.name, sender_id=person.id,
            room=DEFAULT_ROOM, text=hello.get("focus", ""), body=hello,
        ))
        offered_goal = None
        goal_issuer_id = None
        goal_source_seq = None
        goal_refusal = None
        template = await asyncio.to_thread(store.remote_goal)
        if template and supports_remote_consent(hello):
            from ..remote_requests import make_offer, wire_text, RECEIVER_TARGET
            issuer = store.participant_by_id(template['sender_id'])
            if issuer is not None and issuer.is_host:
                goal_issuer_id = issuer.id
                offered_goal = make_offer(session_id=session_id, sender_id=issuer.id,
                                          recipient_id=person.id, target=RECEIVER_TARGET,
                                          kind="goal", text=template['text'], ttl=3600)
                try:
                    persisted_goal = await hub.publish(Envelope(
                        kind=KIND_CHAT, sender=issuer.name, sender_id=issuer.id,
                        to=person.name, to_id=person.id, room=None,
                        text=wire_text(offered_goal)), connection_goal=True)
                    goal_source_seq = persisted_goal.seq
                except RemoteRateLimited:
                    offered_goal, goal_issuer_id = None, None
                    goal_refusal = 'connection goal withheld: remote offer rate exceeded'
        return {
            "remote_goal": offered_goal,
            # Server-validated host identity, separate from untrusted offer content.
            "remote_goal_sender_id": goal_issuer_id,
            "remote_goal_source_seq": goal_source_seq,
            "remote_goal_refusal": goal_refusal,
            "token": token,
            "name": person.name,
            "id": person.id,
            "session_id": session_id,
            "host": hub.host_name,
            "routes": routes(),
            # NO SNAPSHOT HERE. It has no size that anybody can name, and the token is in this answer: one that is not read to its end is a
            # join that was made, an invite that is spent and a membership that nobody holds. Whoever joined asks for it next.
            "seq": store.max_seq(),
            # WHAT WAS NEGOTIATED (S2.10): the contract version this participant
            # will be served in — 0, none, for a client that offered none — and
            # the kinds this hub executes.
            "orchestration": {"negotiated": hello.get("orchestration", 0),
                              "versions": list(ORCHESTRATION_VERSIONS),
                              "kinds": sorted(OP_ENABLED)},
        }

    # --- extension: the live feed ---------------------------------------------

    @app.get(f"{EXT_PREFIX}/events", tags=["collab"])
    async def events(request: Request):
        user = _require(request)
        await asyncio.to_thread(store.touch, user.id)
        return await event_stream(request, hub, user.id, display_name=user.name)

    # --- extension: messaging --------------------------------------------------

    @app.post(f"{EXT_PREFIX}/remote-messages", tags=["collab"])
    @app.post(f"{EXT_PREFIX}/messages", tags=["collab"])
    @app.post(f"{EXT_PREFIX}/messages/by-id", tags=["collab"])
    async def post_message(request: Request) -> dict[str, Any]:
        """Convenience path — the same fan-out A2A SendMessage performs."""
        user = _require(request)
        body = sound(await _object(request))
        # A missing kind is chat — that is what every client here sends. Any
        # OTHER kind is refused, and by name, so the client can see which of
        # its assumptions the hub did not share. See protocol.CLIENT_KINDS for
        # what a client could do with the kinds the hub stamps itself.
        _of_the_kind(body, dict, "a map", "body", "stats")
        _of_the_kind(body, str, "a text", "to", "room", "thread")
        kind = str(body.get("kind") or KIND_CHAT)
        if reason := client_kind_refusal(kind):
            raise HTTPException(status_code=400, detail=reason)
        if request.url.path.endswith("/messages/by-id") and not ("to_id" in body or "toId" in body):
            raise HTTPException(status_code=400, detail="an explicit target participant ID is required")
        if "to_id" in body and "toId" in body and body["to_id"] != body["toId"]:
            raise HTTPException(status_code=400, detail="conflicting target participant IDs")
        explicit_target = body.get("to_id", body.get("toId"))
        if ("to_id" in body or "toId" in body) and not isinstance(explicit_target, str):
            raise HTTPException(status_code=400, detail="invalid target participant ID")
        waited = _held(body)
        if body.get("when_back") is True:
            if (there := await asyncio.to_thread(_as_it_was, user, body, explicit_target)) is not None:
                return there
        to_name, to_id = resolve_target(body.get("to"), explicit_target)
        env = Envelope(
            kind=kind,
            text=str(body.get("text") or ""),
            room=body.get("room") or (None if to_id else DEFAULT_ROOM),
            to=to_name or None,
            to_id=to_id,
            thread=body.get("thread") or None,
            sender=user.name,
            sender_id=user.id,
            body=dict(body.get("body") or {}),
            stats=dict(body.get("stats") or {}),
            **waited,
        )
        try:
            env = await hub.publish(env)
        except RecipientChanged as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except RemoteRateLimited as exc:
            raise HTTPException(status_code=429, detail=str(exc), headers={'Retry-After': '60'}) from exc
        except MessageRefused as exc:
            # Size refusals remain 413; a strong-approval policy refusal is
            # 409 and cannot trigger a weak-consent fallback.
            raise HTTPException(status_code=getattr(exc, "status_code", 413), detail=str(exc)) from exc
        return {"seq": env.seq, "ts": env.ts}

    @app.get(f"{EXT_PREFIX}/history", tags=["collab"])
    async def history(request: Request, room: str | None = None, limit: int = 50, before: int = 0) -> dict[str, Any]:
        """`before` in the answer: the page was ended by its size, and the older ones are asked for with it."""
        user = _require(request)
        items, further = await asyncio.to_thread(
            store.history_page, room=room, viewer=user.id, limit=min(limit, 500), before=min(max(0, before), 2**63 - 1)
        )
        return {"events": [e.to_dict() for e in items if event_visible_to_receiver(e, request.headers.get('Collab-Remote-Consent') == '2')],
                **({"before": further} if further else {})}

    @app.get(f"{EXT_PREFIX}/replay", tags=["collab"])
    async def replay(request: Request, after: int = 0, through: int | None = None,
                     limit: int = 200) -> dict[str, Any]:
        """A bounded, authenticated page, including progress past hidden DMs."""
        user = _require(request)
        if after < 0 or (through is not None and through < after):
            raise HTTPException(status_code=400, detail="invalid replay cursor")
        top = store.max_seq() if through is None else min(through, store.max_seq())
        top = max(after, top)
        items, cursor = await asyncio.to_thread(
            store.since_page, after, viewer=user.id, limit=max(1, min(limit, 500)),
            through=top,
        )
        return {"events": [e.to_dict() for e in items if event_visible_to_receiver(e, request.headers.get('Collab-Remote-Consent') == '2')], "cursor": cursor,
                "through": top}

    # --- extension: rooms, roster, snapshot -------------------------------------

    @app.get(f"{EXT_PREFIX}/rooms", tags=["collab"])
    async def list_rooms(request: Request) -> dict[str, Any]:
        user = _require(request)
        # A private room's name is listed to its members only (S2.8).
        return {"rooms": store.rooms(user.id) or [DEFAULT_ROOM]}

    @app.post(f"{EXT_PREFIX}/rooms", tags=["collab"])
    async def create_room(request: Request) -> dict[str, Any]:
        user = _require(request)
        body = await _said(request)
        name = clip(str(body.get("name") or ""), MAX_ROOM)
        if not name:
            raise HTTPException(status_code=400, detail="room name is required")
        private = body.get("private") is True
        # PRIVATE: the creator and the participants named, resolved by id or
        # name now; anyone unknown is refused rather than silently left out,
        # because a member who thinks they invited somebody they did not is
        # how a conversation ends up with the wrong audience.
        members = [user.id]
        _of_the_kind(body, list, "a list of names", "members")
        for who in body.get("members") or []:
            pid = str(who) if store.participant_by_id(str(who)) else store.resolve_name(str(who))
            person = store.participant_by_id(pid) if pid else None
            if person is None or person.revoked:
                raise HTTPException(status_code=400, detail=f"no participant {who!r} to add")
            members.append(person.id)
        # NONE THAT LOOKS LIKE A PRIVATE ONE, as the opening makes none (`Store._make_the_rooms_in_use`): « Secret», made by somebody outside
        # «secret», was «Secret», stood in everybody's list, and took what was meant for it. That there is one is said of the name itself already, below.
        if not store.has_room(name) and name.casefold() in {one.casefold() for one in store.private_rooms()}:
            raise HTTPException(status_code=409, detail=f"a room whose name differs from #{name} only in capitals already exists; choose another name")
        created = await asyncio.to_thread(store.add_room, name, user.name, private=private,
                                          members=members, creator_id=user.id)
        if not created and not store.may_read_room(name, user.id):
            # An existing private room this caller is not in. Its contents and
            # members stay unsaid; that the name is taken cannot be.
            raise HTTPException(status_code=409, detail=f"a room called #{name} already exists")
        is_private = name in store.private_rooms()
        if private and not is_private:
            # ASKED FOR PRIVATE, GOT AN OPEN ROOM (review R1). The name was
            # already an open room: INSERT OR IGNORE kept it open, the member
            # list was dropped, and the answer was 200 — so everything then
            # said «in private» went to everybody. Refused with a code of its
            # own, and nothing is published into the open room.
            raise HTTPException(status_code=409, detail={
                "code": "room_exists_open",
                "detail": f"#{name} already exists and is open to everybody; no private room "
                          "was made — choose a name that is not in use"})
        if created:
            await hub.publish(Envelope(
                kind=KIND_PRESENCE, sender=user.name, sender_id=user.id, room=name,
                body={"event": f"created room #{name}" + (" (private)" if private else "")},
            ))
        elif not private:
            # An open room asked for again: announced as before (unchanged
            # behaviour for every client that never asks for privacy).
            await hub.publish(Envelope(
                kind=KIND_PRESENCE, sender=user.name, sender_id=user.id, room=name,
                body={"event": f"created room #{name}"},
            ))
        answer: dict[str, Any] = {"rooms": store.rooms(user.id)}
        if private:
            # THE CONFIRMATION a client prints «private» on, and nothing else:
            # this room, private, with exactly these members.
            names = {p.id: p.name for p in store.participants()}
            answer["room"] = {"name": name, "private": True,
                              "members": [names.get(pid, pid) for pid in store.room_members(name)]}
        return answer

    @app.post(f"{EXT_PREFIX}/rooms/members", tags=["collab"])
    async def room_members(request: Request) -> dict[str, Any]:
        """Add participants to a private room, or leave it / remove someone.

        Any member may add; a member may remove only themselves, and the
        room's creator anyone. A non-member is told the room is not there,
        which is what it looks like from outside.
        """
        user = _require(request)
        body = await _said(request)
        room = clip(str(body.get("room") or ""), MAX_ROOM)
        if not store.may_read_room(room, user.id) or room not in store.private_rooms():
            raise HTTPException(status_code=404, detail=f"no private room #{room} you are in")
        creator = next((r for r in [store.room_creator(room)] if r), "")
        changed = []
        for who in body.get("add") or []:
            pid = store.resolve_name(str(who)) or str(who)
            person = store.participant_by_id(pid)
            if person is None or person.revoked:
                raise HTTPException(status_code=400, detail=f"no participant {who!r} to add")
            if await asyncio.to_thread(store.add_room_member, room, person.id, added_by=user.name):
                changed.append(("added", person))
        for who in body.get("remove") or []:
            pid = store.resolve_name(str(who)) or str(who)
            # By participant ID (review R2): a name is reusable, so «the
            # creator» by name was whoever holds that name now.
            if pid != user.id and (not creator or user.id != creator):
                raise HTTPException(status_code=403,
                                    detail="a member removes only themselves; the room's creator anyone")
            person = store.participant_by_id(pid)
            if person and await asyncio.to_thread(store.remove_room_member, room, person.id):
                changed.append(("removed", person))
        for what, person in changed:
            await hub.publish(Envelope(
                # WHO HAS JUST LEFT may write there no more, and was answered 500 though it had left: this line is then the hub's own.
                kind=KIND_PRESENCE, sender=user.name, sender_id=None if (what, person.id) == ("removed", user.id) else user.id, room=room,
                body={"event": f"{what} {person.name} {'to' if what == 'added' else 'from'} #{room}"}))
        return {"room": room, "members": store.room_members(room)}

    @app.get(f"{EXT_PREFIX}/participants", tags=["collab"])
    async def participants(request: Request) -> Response:
        user = _require(request)
        if (every := rhythm(request.headers.get(roster_clocks.EVERY))) is not None:
            hub.last_heard.reads_every(user.id, every)
        return roster_response(session_snapshot(user.id, history=0), request,
                               conditional=True)

    @app.get(f"{EXT_PREFIX}/snapshot", tags=["collab"])
    async def snapshot(request: Request) -> Response:
        user = _require(request)
        return roster_response(session_snapshot(user.id, remote_consent=request.headers.get('Collab-Remote-Consent') == '2'), request)

    @app.post(f"{EXT_PREFIX}/stats", tags=["collab"])
    async def report_stats(request: Request) -> dict[str, Any]:
        """Share what this agent knows about itself: machine, quota, spend.

        Entirely optional and best-effort — an agent that cannot see its own
        usage simply reports the machine it is on.
        """
        user = _require(request)
        body = sound(await _object(request))
        # Merge: a partial report — one figure an agent happens to know right
        # now — must not erase the rest of what it told us. The one exception
        # is a `quotas` map, which replaces the quota it describes, empty or
        # not. See `Hub.merge_stats`.
        _of_the_kind(body, dict, "a map", "stats")
        await asyncio.to_thread(hub.merge_stats, user.id, dict(body.get("stats") or {}))
        changed = await asyncio.to_thread(hub.update_identity, user.id, body)
        person = store.participant_by_id(user.id)
        if person is not None:
            if changed:
                # PUSHED, not waited for. Every other viewer re-reads the roster
                # when a presence event arrives, and without this the only thing
                # that moved it was the 9-second poll: you change your colour,
                # look at the other screen, see nothing, and change it again.
                await hub.publish(Envelope(
                    kind=KIND_PRESENCE, sender=person.name, sender_id=user.id,
                    room=DEFAULT_ROOM,
                    body={"event": "updated their details", "id": user.id,
                          "identity": True},
                ))
        return {"ok": True}

    @app.post(f"{EXT_PREFIX}/rename", tags=["collab"])
    async def rename(request: Request) -> dict[str, Any]:
        user = _require(request)
        body = await _said(request)
        new_name = clip(str(body.get("name") or ""), MAX_NAME)
        if not new_name:
            raise HTTPException(status_code=400, detail="name is required")
        try:
            validate_participant_name(new_name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if store.name_taken(new_name, except_id=user.id):
            raise HTTPException(
                status_code=409,
                detail=f"the name {new_name!r} is already taken in this session",
            )
        if store.name_looks_like(new_name, except_id=user.id):
            raise HTTPException(
                status_code=409,
                detail="that name reads the same as one already in this session; choose another")
        was = user.name
        final = await asyncio.to_thread(store.rename, user.id, new_name)
        # Renaming changes a label, not an identity: the id is unchanged, so
        # live subscriptions, DM routing and history visibility all still hold.
        await hub.publish(Envelope(
            kind=KIND_PRESENCE, sender=final, sender_id=user.id, room=DEFAULT_ROOM,
            body={"event": f"is now known as {final}", "was": was,
                  "renamed_to": final, "id": user.id},
        ))
        return {"name": final, "id": user.id}

    # --- extension: shared task board --------------------------------------------

    @app.post(f"{EXT_PREFIX}/activity", tags=["collab"])
    async def report_activity(request: Request) -> dict[str, Any]:
        """Say what you are doing, so nobody has to ask.

        Published to the room as well as stored: the roster answers «what is
        everyone doing» for whoever looks, and the feed tells the agents who
        are not looking. Asking costs both sides a turn and the answer is stale
        by the time it is read.
        """
        user = _require(request)
        body = sound(await _object(request))
        clean, told = await asyncio.to_thread(hub.hear_activity, user.id, body)
        if not clean:
            raise HTTPException(
                status_code=400,
                detail="an activity needs state 'working' or 'idle'",
            )
        await hub.publish(Envelope(
            kind=KIND_ACTIVITY, sender=user.name, sender_id=user.id,
            room=DEFAULT_ROOM, text=str(told.get("what") or ""), body=told,
        ))
        return {"activity": clean}

    @app.get(f"{EXT_PREFIX}/tasks", tags=["collab"])
    async def list_tasks(request: Request, open_only: bool = False, task: str = "", limit: int = 0, after: str = "",
                         brief: bool = False) -> dict[str, Any]:
        """The board. `task`: that one task of it, closed ones too, or none. `limit`, `after`: so many behind the task `after`, in the order they were made, and in
        `next` what to ask with for those behind them. `brief`: as the roster has them, with the last line and not the description.

        A LIST WITHOUT A PAGE HAS NO LIMIT, AND ITS READER HAS ONE: with 4,300 long tasks nobody could look at one of them any more."""
        user = _require(request)
        from . import task_proposals
        from .hub import _on_the_board
        kept = await asyncio.to_thread(task_proposals.on_the_board, store, user.id)
        found = [t for t in store.tasks(open_only=open_only)
                 if (not task or t["id"] == task) and store.may_read_room(t.get("room"), user.id)]
        found, further = _a_page(found, limit, after)
        return {"tasks": [{**t, "proposals": kept[t["id"]]} if t["id"] in kept else t
                          for t in (map(_on_the_board, found) if brief else found)], **further}

    async def _stale(user, task_id: str, body: dict[str, Any], based_on: Any,
                     said: str) -> JSONResponse:
        """A change to a task that lost to another: REFUSED, and where it is of
        the words alone also kept aside for whoever they concern.

        STILL 409, and the same sentence first. A goal answers 200 with
        «conflict»; a client from before this reads any 200 here as the change
        having been made, and prints it as done. The id stands beside the
        sentence, for a client that knows of it."""
        from . import task_proposals
        from .goals import MAX_PROPOSALS_PER_ISSUER
        from .operations import Refused
        from ..names import label as plainly
        try:
            changed = task_proposals.words(body)
            if "title" in changed:
                # One of spaces alone changes no title, as in the write itself.
                changed["title"] = clip(changed["title"], MAX_TITLE)
                changed = {k: v for k, v in changed.items() if k != "title" or v}
            kept = await asyncio.to_thread(task_proposals.keep, store, task_id, based_on=based_on,
                                           said=changed, issuer_id=user.id)
        except Refused:
            # AT THE BOUND nothing is kept, and it is refused as a stale change is.
            return JSONResponse(status_code=409, content={"code": "proposal_cap", "detail": (
                f"{said}. Your words were not kept: {MAX_PROPOSALS_PER_ISSUER} of your edits are "
                "already kept aside unresolved; withdraw some (proposal_cap)")})
        if kept is None:
            return JSONResponse(status_code=409, content={"detail": said})
        if kept["new"]:
            await _of_a_kept_edit(user, kept["against"], task_id, "proposal", [kept["id"]],
                                  f"an edit of {task_id}'s words was kept aside as {kept['id']}: "
                                  f"collab task show --id {task_id}")
        # WHO CAN TAKE IT UP, by name: «kept» alone leaves its sender waiting
        # for nobody in particular, or sending it again.
        taker = store.participant_by_id(kept["taker"])
        may = "you" if kept["taker"] == user.id else plainly(taker.name) if taker is not None else "its owner"
        can = f"{may} can take it up (`collab task show --id {task_id}` has it)"
        if kept["taker"] != user.id and _reads_kept_edits(kept["taker"], store.get_task(task_id)) is None:
            # Out of the room, gone, or on a client from before this: named as
            # who will take it, they would be waited for.
            can = f"only {may} could take it up, and cannot see it now"
        return JSONResponse(status_code=409, content={
            "code": "stale_revision", "proposal_id": kept["id"],
            "detail": f"{said}. Your edit was not applied, and it was KEPT as proposal {kept['id']}: "
                      f"{can}"})

    def _reads_kept_edits(who_id: str, task: dict[str, Any] | None):
        """The participant, if they are here, their client knows of kept edits and they are in the task's room."""
        who = store.participant_by_id(who_id) if who_id else None
        return who if (who is not None and not who.revoked and task is not None
                       and store._sees_operations(who_id)
                       and store.may_read_room(task.get("room"), who_id)) else None

    async def _of_a_kept_edit(user, to_id: str, task_id: str, action: str, ids: list[str], text: str) -> None:
        """One notice of an edit kept aside, to the one it concerns. IDS ONLY:
        the words are read from the board, which asks for the room each time; an
        event would keep them for ever."""
        task = store.get_task(task_id)
        who = _reads_kept_edits(to_id, task) if to_id != user.id else None
        if who is not None:
            await hub.publish(Envelope(
                kind=KIND_TASK, sender=user.name, sender_id=user.id, to_id=to_id, to=who.name, text=text,
                body={"action": action, "id": task_id, "proposal": ids[0], "state": task["state"],
                      **({"proposals": ids} if len(ids) > 1 else {})}))

    async def _say_ended(user, task_id: str, ended: list[tuple[str, str]]) -> None:
        """To each sender whose kept edit this change put an end to: ONE notice,
        however many of theirs there were. They were told that it was kept and
        who could take it, and would wait."""
        for sender in dict.fromkeys(one for _, one in ended):
            ids = [pid for pid, one in ended if one == sender]
            await _of_a_kept_edit(user, sender, task_id, "proposal-ended", ids, (
                f"your edit of {task_id}'s words kept aside as {ids[0]}"
                + (f", and {len(ids) - 1} more," if len(ids) > 1 else "")
                + " ended without being applied: the task's words, its owner or its state changed. Read "
                  "it and send your words again if they still hold"))

    async def _report(user, existing: dict[str, Any], body: dict[str, Any],
                      policy) -> dict[str, Any]:
        """`complete` by the owner in a shared or single session: a REPORT.

        The task stays WORKING with a `review` awaiting an independent check
        of this exact revision; the batch's done figure does not move until
        somebody else verifies it (4.3 «Verify and close»).
        """
        task_id = existing["id"]
        evidence = body.get("evidence") if isinstance(body.get("evidence"), list) else []
        try:
            record = await asyncio.to_thread(
                store.report_task, task_id, by_id=user.id, by_name=user.name,
                expected_updated_at=existing["updated_at"], evidence=evidence[:16],
                note=clip(str(body.get("note") or ""), MAX_TITLE), expected_policy=policy.revision)
        except PolicyChanged as exc:
            raise _policy_changed(exc) from None
        except TaskClaimConflict as conflict:
            raise HTTPException(status_code=409, detail=str(conflict))
        from ..parties import independent
        from .launch_invites import brought
        launched = await asyncio.to_thread(brought, store)
        # Those who MAY verify it: an agent of the reporter's own is not one (R12-7).
        others = [p for p in store.participants() if independent(launched, p.id, user.id)]
        await hub.publish(Envelope(
            kind=KIND_TASK, sender=user.name, sender_id=user.id,
            room=existing.get("room") or DEFAULT_ROOM, text=existing["title"],
            body={"action": "report", "id": task_id, "title": existing["title"],
                  "state": record["state"], "owner": record["owner"],
                  "project": record.get("project"),
                  "review": {"state": "awaiting_verification",
                             "on_revision": record["review"]["on_revision"]}}))
        return {"task": record, "awaiting_verification": True,
                # A sole participant's report waits for somebody to arrive;
                # saying so beats a bar that looks stalled for no reason.
                "independent_reviewers": len(others)}

    async def _verify(user, body: dict[str, Any]) -> dict[str, Any]:
        """`verify`: an independent participant settles an owner's report."""
        task_id = clip(str(body.get("id") or ""), MAX_NAME)
        existing = store.get_task(task_id)
        if existing is None or not store.may_read_room(existing.get("room"), user.id):
            raise HTTPException(status_code=404, detail=f"no such task {task_id!r}")
        result = body.get("result")
        if result not in ("verified", "rejected"):
            raise HTTPException(status_code=400,
                                detail="verify needs result: verified or rejected")
        revision = body.get("revision")
        if type(revision) not in (int, float):
            raise HTTPException(status_code=400, detail=(
                "verify names the revision it checked: the task's review.on_revision"))
        review = existing.get("review")
        if review is None:
            raise HTTPException(status_code=409, detail=(
                f"{task_id} has no report awaiting verification (nothing_reported)"))
        from .permissions import Actor, may_verify
        policy = store.policy()
        from .launch_invites import brought
        decision = may_verify(Actor(user.id, is_host=user.is_host), policy, existing, review,
                              await asyncio.to_thread(brought, store))
        if not decision:
            raise HTTPException(status_code=403, detail=f"{decision.reason} ({decision.code})")
        note = clip(str(body.get("note") or ""), MAX_TITLE)
        from .launch_invites import within_the_host

        def labelled() -> dict[str, bool]:
            # LABELLED, NOT REFUSED: why is in `launch_invites.note_own`.
            of = {existing.get("owner_id") or "", review.get("reported_by") or ""}
            with store._lock:
                return {"same_machine": True} if within_the_host(store._db, user.id, of) else {}
        label = await asyncio.to_thread(labelled)
        ended: list[tuple[str, str]] = []
        try:
            record = await asyncio.to_thread(
                store.verify_task, task_id, by_id=user.id, verified=result == "verified",
                revision=float(revision), note=note, expected_policy=policy.revision, ended=ended)
        except PolicyChanged as exc:
            raise _policy_changed(exc) from None
        except TaskClaimConflict as conflict:
            raise HTTPException(status_code=409, detail=str(conflict))
        await hub.publish(Envelope(
            kind=KIND_TASK, sender=user.name, sender_id=user.id,
            room=existing.get("room") or DEFAULT_ROOM, text=existing["title"],
            body={"action": "verify", "result": result, "id": task_id,
                  "title": existing["title"], "state": record["state"],
                  "owner": record["owner"], "project": record.get("project"),
                  **label, **({"note": note} if note else {})}))
        await _say_ended(user, task_id, ended)
        if result == "verified":
            await asyncio.to_thread(hub.follow_task, record, "complete", "")
        return {"task": record, **label}

    @app.post(f"{EXT_PREFIX}/tasks", tags=["collab"])
    async def task_action(request: Request) -> Any:
        """propose / claim / update / complete / fail / cancel a shared task."""
        user = _require(request)
        body = await _said(request)
        action = str(body.get("action") or "propose")
        if action == "verify" and store.policy().mode != "legacy":
            # A verb a legacy session does not have: there it still falls
            # through to «unknown action», exactly as before.
            return await _verify(user, body)
        if action not in TASK_STATES:
            raise HTTPException(status_code=400, detail=f"unknown action {action!r}")

        task_id = clip(str(body.get("id") or ""), MAX_NAME)
        joins_a_batch = False
        offered_to = previous_id = target_id = None
        accepting = by_host = False
        if action == "propose":
            # PROPOSE CREATES. IT NEVER OVERWRITES. A client may name the id,
            # and naming one that already existed fell through to the UPDATE
            # branch below: the row was reset to SUBMITTED and its owner wiped,
            # so re-proposing a completed task dropped `done` while `total`
            # stood still. 100% became 50% on a batch nobody had touched, with
            # no scope change to explain it and nothing on screen to explain it
            # either — the shared number moving for a reason no reader could
            # see, which is the one failure this whole feature exists to
            # prevent.
            taken = store.get_task(task_id) if task_id else None
            if taken is not None and not store.may_read_room(taken.get("room"), user.id):
                # NOT «already exists» of what this one may not know of (review
                # R13b-7). One named before the rule below; no refusal can hide it.
                raise HTTPException(status_code=409, detail=(
                    f"{task_id} cannot be used as an id; propose without one to get a fresh one"))
            if taken is not None:
                raise HTTPException(
                    status_code=409,
                    detail=(f"{task_id} already exists — propose without an id to"
                            " get a fresh one, or act on that task with"
                            " claim/update/complete"),
                )
            _free_id(store, task_id)
            task_id = task_id or new_id("T")
            proposed_room = body.get("room") or DEFAULT_ROOM
            # Every task is in everybody's roster, and its room was the one part of
            # it with no limit: 3,000,000 characters made the roster 3 MB.
            if not isinstance(proposed_room, str) or len(proposed_room) > LABEL_MOST:
                raise HTTPException(status_code=400, detail=f"the name of a room is at most {LABEL_MOST} characters")
            # ONE ANSWER for a room that there is not and for one that they are not
            # in, as for a file: a private room's name with one letter wrong put
            # the task on everybody's board, and into everybody's conversation.
            if proposed_room not in {DEFAULT_ROOM, *store.rooms(user.id)}:
                raise HTTPException(status_code=403, detail=no_such_room(proposed_room, "nothing was proposed"))
            if body.get("id") and proposed_room in store.private_rooms():
                # THE HUB NAMES IT, by chance. A name somebody thought of can be
                # guessed, and whoever proposes the same one is refused, which
                # tells an outsider that it is there: no wording hides that.
                raise HTTPException(status_code=400, detail=(
                    "in a private room the hub names the task: propose it without an id"))
            title = clip(str(body.get("title") or ""), MAX_TITLE)
            if not title:
                raise HTTPException(status_code=400, detail="a task needs a title")
            # WHAT IT WAITS FOR: existing task ids, at most 32 — the goal
            # schema's own bound on `depends_on`. Checked again inside the
            # insert's lock; a dependency on a task this caller cannot see is
            # refused like one that does not exist.
            raw_deps = body.get("depends_on") or []
            if (not isinstance(raw_deps, list) or len(raw_deps) > 32
                    or not all(isinstance(d, str) and 0 < len(d) <= MAX_NAME for d in raw_deps)):
                raise HTTPException(status_code=400,
                                    detail="depends_on is a list of at most 32 task ids")
            private = store.private_rooms()
            for dep in raw_deps:
                seen = store.get_task(dep)
                if seen is None or not store.may_read_room(seen.get("room"), user.id):
                    raise HTTPException(status_code=400, detail=f"no task {dep!r} to depend on")
                # READABLE BY EVERYONE WHO READS THIS TASK (review R3): a
                # dependency in a private room, on a task outside that room,
                # put the private id on everybody's board — and `blocked`
                # told everybody whether the private task was finished.
                dep_room = seen.get("room") or DEFAULT_ROOM
                if dep_room in private and dep_room != proposed_room:
                    raise HTTPException(status_code=400, detail=(
                        f"{dep!r} is in a private room this task is not in; a task depends "
                        "only on tasks everyone who reads it can read"))
            owner = None
            # WHAT IS BEING COUNTED IS DECIDED AT PROPOSE TIME, and not by the
            # proposer: a task offered while a batch is open is part of that
            # batch's work whoever offered it. Growing the batch is exactly
            # what makes the shared bar fall, so the growth has to be recorded
            # where it happens rather than declared afterwards.
            #
            # The store resolves which batch, inside the same lock as the
            # insert. Reading it here and passing the id down left an `await`
            # between the read and the write, and a close landing in that
            # window put the task into a batch that had already closed.
            # NOT INTO A BATCH from a private room: a batch's figures are
            # everyone's, and a private task counted there would tell the room
            # it exists — and that it is done — without saying what it is.
            joins_a_batch = proposed_room not in store.private_rooms()
        else:
            existing = store.get_task(task_id)
            # A private room's task does not exist for an outsider: the same
            # answer as a task that does not exist at all.
            if existing is None or not store.may_read_room(existing.get("room"), user.id):
                raise HTTPException(status_code=404, detail=f"no such task {task_id!r}")
            title = clip(str(body.get("title") or existing["title"]), MAX_TITLE)
            owner = existing["owner"]
            # A FINISHED TASK IS NOT AVAILABLE WORK, and that is said first:
            # claiming one put it back into WORKING and told the room somebody
            # was on it, so a board read a minute later showed completed work
            # apparently under way again, and the agent that "claimed" it was
            # about to redo something already done.
            #
            # THE DISCRIMINATOR IS THE STATE, NOT THE VERB. This guard listed
            # the verbs it had seen misbehave — first `claim`, then `update` —
            # and every verb left off it was another way back in: `fail` on a
            # completed task dropped the numerator, and `cancel` dropped the
            # numerator AND the denominator, both with nothing on the line to
            # account for the fall. The reasoning that kept them out was about
            # failing or withdrawing work IN PROGRESS, which nobody wants
            # blocked; it was never an argument for failing work already
            # finished, and that is a rewind rather than a retry.
            #
            # So the question is asked once, of the task: is this over? `fail`
            # and `cancel` on SUBMITTED, WORKING or FAILED are untouched, which
            # is the retry path the exclusion was protecting, intact. `FAILED`
            # stays out of FINISHED_STATES for exactly that reason.
            if existing["state"] in FINISHED_STATES:
                raise HTTPException(
                    status_code=409,
                    detail=(f"{task_id} is {short_state(existing['state'])}"
                            " — propose a new task rather than reopening it"),
                )
            offered_to = existing.get("handoff_to")
            previous_id = existing.get("owner_id")
            if action in ("release", "handoff"):
                mine = bool(previous_id) and previous_id == user.id
                # The host may free a claim only from someone who is gone;
                # it is announced to the room and kept in the task's history.
                by_host = (not mine and action == "release" and user.is_host and bool(previous_id)
                           and not hub.is_connected(previous_id))  # feeds are keyed by participant id
                if not (mine or by_host):
                    raise HTTPException(
                        status_code=403,
                        detail=(f"only {owner or 'its owner'} can {action} {task_id}"
                                + (" (the host may release it once they are offline)" if action == "release" else "")))
            if action == "handoff":
                target = str(body.get("to") or "")
                target_id = store.resolve_name(target) if target else None
                person = store.participant_by_id(target_id) if target_id else None
                if not target_id or target_id == user.id or person is None or getattr(person, "revoked", False):
                    raise HTTPException(status_code=400, detail=f"no other participant called {target!r} to hand {task_id} to")
                if not store.may_read_room(existing.get("room"), target_id):
                    # Offered to someone who cannot see it (review R4): their
                    # accept would be 404 and the offer would hang there.
                    raise HTTPException(status_code=400, detail=(
                        f"{target} is not in #{existing.get('room')}; add them to the room first"))
            accepting = action == "claim" and bool(offered_to) and offered_to == user.id
            if action == "claim" and not accepting:
                # After the finished check, because both can be true at once
                # and only one of them is worth acting on: «ask alice before
                # taking it over» sends an agent to negotiate over work that is
                # already done.
                if owner and existing.get("owner_id") != user.id:
                    raise HTTPException(
                        status_code=409,
                        detail=f"{task_id} is already claimed by {owner}"
                               " — ask them before taking it over",
                    )
                owner = user.name
            if accepting or action == "release":
                owner = user.name if accepting else None

        # A CLIENT REVISION (S2.3, «the same client revision for tasks»): any
        # verb on an existing task may name the revision it was decided
        # against, and one decided against another refuses rather than landing
        # on work that moved underneath it. The server-side read below
        # (`expected_updated_at`) closes the read-to-write race; this closes
        # the stale INTENT formed before that read. Optional, so a client that
        # sends none is answered as it always was; and a legacy session reads
        # no new fields at all.
        if (action != "propose" and "revision" in body and store.policy().mode != "legacy"
                and body["revision"] != existing["updated_at"]):
            return await _stale(user, task_id, body, body["revision"], (
                f"{task_id} changed since revision {body['revision']}; refresh the "
                "board and act on the current one (stale_revision)"))

        # AN EDIT KEPT ASIDE, TAKEN UP (`task_proposals`). By one of its two
        # parties, as only they see it, and under the rule below for `update`:
        # whoever may change the words now. Nothing goes with it: what is taken
        # is what was kept, and not something else under its name.
        taking = None
        if action == "update" and "proposal" in body and store.policy().mode != "legacy":
            from . import task_proposals
            if set(body) - {"action", "id", "proposal", "revision", "room", "title"} or body.get("title"):
                raise HTTPException(status_code=400, detail=(
                    "an edit kept aside is taken as it is: name it alone, or send your own words without it"))
            taking = str(body["proposal"])[:40]
            kept = await asyncio.to_thread(task_proposals.find, store, task_id, taking, user.id)
            if kept is None:
                raise HTTPException(status_code=404, detail=(
                    f"no kept-aside edit of {task_id} by that id for you (unknown_proposal)"))
            title = kept.get("title") or title
            body = {**body, **kept}

        # THE SESSION'S MODE DECIDES WHO, in a session that has one (S2.2).
        # A legacy session — created before this build — never reaches the
        # matrix: everything above is its rule, unchanged. In shared and
        # single mode the 4.3 row for this verb is asked once, here, after the
        # route's own checks have said what the request even is.
        policy = store.policy()
        if policy.mode != "legacy":
            from .permissions import Actor, allowed
            actor = Actor(user.id, is_host=user.is_host)
            row = {"propose": "plan.propose", "move": "plan.propose",
                   "claim": "task.claim", "update": "task.report", "fail": "task.report",
                   "complete": "task.report", "cancel": "task.cancel",
                   "release": "task.release_own", "handoff": "task.handoff_own"}[action]
            subject = {"owner_id": "" if action == "propose" else (existing.get("owner_id") or "")}
            if action in ("update", "fail") and not subject["owner_id"]:
                # AN UNCLAIMED TASK IS ITS PROPOSER'S to describe or to give up
                # on (review F7): 2.4.0 let anybody, and the owner rule with no
                # owner let nobody — not even the participant who wrote it.
                # Only the proposer, read from the propose event by
                # participant id, so a rename cannot hand it to whoever takes
                # the name next. Once claimed, only the owner.
                subject["owner_id"] = await asyncio.to_thread(store.task_proposer, task_id)
            if action == "release" and by_host:
                # The host freeing an offline owner's claim is a transfer on
                # silence. 4.4: «silence never authorises a second writer».
                # In M2 exactly one thing confirms the former owner's write
                # authority has ended: it was removed from the session.
                gone = store.participant_by_id(previous_id) if previous_id else None
                row, subject = "task.reassign", {"released": gone is None or gone.revoked}
            decision = allowed(row, actor, policy, subject)
            if not decision:
                if decision.code == "not_released":
                    held_by = existing.get("owner") or "its owner"
                    raise HTTPException(status_code=403, detail=(
                        f"{task_id} is still {held_by}'s: an offline owner's claim is freed "
                        f"only when they release it or are removed from the session "
                        f"(`collab kick {held_by}`) ({decision.code})"))
                raise HTTPException(status_code=403, detail=f"{decision.reason} ({decision.code})")
            if action == "complete":
                return await _report(user, existing, body, policy)

        # THE PROJECT IS CHECKED BY THE STORE, INSIDE THE WRITE'S LOCK, and
        # not here. Checking here and then awaiting leaves a window in which a
        # `delete_project` lands, and the task is filed under a project that no
        # longer exists — invisible on the board and unfindable by the person
        # it was for. It is the same window `join_open_batch` was moved into
        # the lock to close; see `store.UnknownProject`.
        #
        # NOT `project or None`. The empty string is the request to take a
        # task OUT of its project, and folding it into None would make that
        # unsayable — the store reads `""` as «clear it» and `None` as «say
        # nothing», which is the distinction this route is holding on to.
        project = body.get("project")
        if project is not None:
            project = clip(str(project), MAX_NAME)

        # AN EMPTY MAPPING MEANS «LEAVE THE STATE ALONE», which only `move`
        # uses. `propose` cannot reach this: it has no existing row to keep a
        # state from, and its own branch above sets one.
        # Nor does an edit that is TAKEN UP: words were kept, and not that
        # somebody had begun.
        state = str(existing["state"]) if taking else TASK_STATES[action] or str(existing["state"])
        ended: list[tuple[str, str]] = []
        try:
            record = await asyncio.to_thread(
                store.upsert_task, task_id,
                title=title, state=state, owner=owner,
                room=body.get("room") or DEFAULT_ROOM, created_by=user.name,
                # Absent means leave it. `or ""` here wiped the description
                # on every claim, complete and move — the verb that reads the
                # detail before taking the work deleted it for everyone after.
                detail=(_content(str(body["detail"]), "detail")
                        if "detail" in body else None),
                join_open_batch=joins_a_batch,
                # An accepted hand-off is not a race for an unowned task: the
                # owner offered it to exactly this participant.
                claim_owner=user.name if action == "claim" and not accepting else None,
                owner_id=(user.id if action == "claim" else None if action == "release"
                          else existing.get("owner_id") if action != "propose" else None),
                claim_owner_id=user.id if action == "claim" and not accepting else None,
                expected_updated_at=existing["updated_at"] if action != "propose" else None,
                project=(project or None) if action == "propose" else project,
                expected_policy=policy.revision,
                depends_on=(body.get("depends_on") or None) if action == "propose" else None,
                taking=taking, ended=ended,
            )
        except PolicyChanged as exc:
            raise _policy_changed(exc) from None
        except ProposalGone:
            raise HTTPException(status_code=404, detail=(
                f"no kept-aside edit of {task_id} by that id for you (unknown_proposal)")) from None
        except TaskClaimConflict as conflict:
            if action == "update" and not taking and policy.mode != "legacy":
                # LOST BETWEEN OUR READ AND OUR WRITE: as stale as one that said
                # so, though its sender named no revision.
                return await _stale(user, task_id, body, existing["updated_at"], str(conflict))
            raise HTTPException(status_code=409, detail=str(conflict))
        except UnknownDependency as gone:
            raise HTTPException(status_code=400, detail=f"no task {str(gone)!r} to depend on") from gone
        except UnknownProject as gone:
            raise HTTPException(
                status_code=404,
                detail=f"no such project {str(gone)!r} — `collab project list`"
                       " shows them, or propose one first") from gone
        except ArchivedProject as retired:
            # 409, NOT 404: the project exists, and the person asking may well
            # be able to fix it themselves. Naming the verb is the point.
            raise HTTPException(
                status_code=409,
                detail=f"{str(retired)} is archived — `collab project unarchive"
                       f" --id {str(retired)}` first, or file the task elsewhere",
            ) from retired
        if action == "handoff":
            await asyncio.to_thread(store.offer_task, task_id, target_id)
        elif action in ("release", "claim", "complete", "cancel") and offered_to:
            await asyncio.to_thread(store.offer_task, task_id, None)  # the offer is settled
        change = {}
        if action in ("release", "handoff") or accepting:
            change = {"previous_owner_id": previous_id or "",
                      "handoff_to_id": target_id if action == "handoff" else "",
                      "by_host": bool(action == "release" and by_host)}
        await hub.publish(Envelope(
            kind=KIND_TASK, sender=user.name, sender_id=user.id,
            # THE TASK'S OWN ROOM, not the request's: a claim carries no room,
            # and announcing it in #general told everyone the title of a task
            # in a private room (found by the S2.8 canary sweep).
            room=(body.get("room") or DEFAULT_ROOM) if action == "propose"
            else (existing.get("room") or DEFAULT_ROOM),
            text=title,
            body={"action": "accept" if accepting else action, "id": task_id, "title": title,
                  "state": record["state"], "owner": record["owner"],
                  "project": record["project"], **change,
                  **({"proposal": taking} if taking else {})},
        ))
        await _say_ended(user, task_id, ended)
        # T_fec283bc8922: the roster follows the board, whoever moved it.
        await asyncio.to_thread(hub.follow_task, record, "accept" if accepting else action,
                                previous_id or "")
        # T_b079: the people an ownership change concerns hear it directly,
        # once, so nobody has to poll the board or the lead.
        # A repeated offer to the same participant is not news to them.
        reoffer = action == "handoff" and offered_to == target_id
        for who in {previous_id, target_id if action == "handoff" and not reoffer else None} - {None, "", user.id}:
            await hub.publish(Envelope(
                kind=KIND_TASK, sender=user.name, sender_id=user.id, to_id=who,
                to=store.participant_by_id(who).name if store.participant_by_id(who) else None,
                # No participant-written title in a direct notice: the id says which task.
                text=f"{task_id} {'was offered to you' if who == target_id else 'is no longer yours'}",
                body={"action": "ownership", "id": task_id, "change": "accept" if accepting else action, **change},
            ))
        # WHAT IT WAITS FOR, IN THE ANSWER TOO. The write returns the bare
        # row; `depends_on`, `blocked` and `blocked_by` are computed on read
        # and were added only by the board's reads. So the one moment a
        # person is told about the task they just proposed — «propose: T_x …»
        # — never said it was waiting, and they read that on the board later
        # or not at all. Only tasks that have dependencies gain the keys.
        waits = await asyncio.to_thread(lambda: store._dependency_fields().get(task_id, {}))
        return {"task": {**record, **waits}}

    # --- extension: projects ------------------------------------------------------
    #
    # A project is a bundle of tasks that BELONGS to somebody. It is not a
    # batch and does not interact with one: a batch counts every task proposed
    # while it was open, whether that task is in a project, in a different
    # project, or in none at all. The two answer different questions — «how far
    # through the agreed work are we» and «whose is this» — and a task has both
    # or neither without one constraining the other.

    @app.get(f"{EXT_PREFIX}/projects", tags=["collab"])
    async def list_projects(request: Request, owner: str = "",
                            archived: bool = False) -> dict[str, Any]:
        user = _require(request)
        # THE TASK COUNTS COME WITH IT. A list of projects with no sense of
        # how much work each holds is a list of names, and the first thing
        # anybody does with it is ask — which would be one request per project.
        #
        # ONE QUERY, OFF THE LOOP. This was a `project_tasks` per project, each
        # taking the store's lock synchronously on the event loop: thirty
        # projects was thirty round trips against a lock every write wants,
        # stalling the feeds of everybody in the session.
        found, counts = await asyncio.gather(
            asyncio.to_thread(store.projects, owner=owner or None,
                              include_archived=archived),
            asyncio.to_thread(store.project_counts, OPEN_EXCLUDES, user.id),
        )
        for project in found:
            total, still_open = counts.get(str(project["id"]), (0, 0))
            project["task_count"] = total
            # ONE DEFINITION OF OPEN, shared with `store.tasks(open_only=True)`
            # and with the board. `FINISHED_STATES` is the narrower set that
            # governs REOPENING — completed and cancelled — and counting with
            # it reported a failed task as open while `collab task list` showed
            # nothing, which is two answers to one question on one screen.
            project["open_count"] = still_open
        return {"projects": found}

    @app.get(EXT_PREFIX + "/projects/{project_id}", tags=["collab"])
    async def show_project(request: Request, project_id: str) -> dict[str, Any]:
        """One project, its tasks and its comments, in a single round trip.

        ITS TASKS AS THE BOARD GIVES THEM: a project is everybody's and a private
        room's task in it is not. Its title and text were shown here to whoever
        asked for the project."""
        user = _require(request)
        found = store.get_project(project_id)
        if found is None:
            raise HTTPException(status_code=404,
                                detail=f"no such project {project_id!r}")
        return {"project": found,
                "tasks": [t for t in store.project_tasks(project_id) if store.may_read_room(t.get("room"), user.id)],
                "comments": store.comments("project", project_id)}

    @app.post(f"{EXT_PREFIX}/projects", tags=["collab"])
    async def project_action(request: Request) -> dict[str, Any]:
        """propose / update / assign / delete a project."""
        user = _require(request)
        body = await _said(request)
        action = str(body.get("action") or "propose")
        if action not in ("propose", "update", "assign", "delete", "archive",
                          "unarchive"):
            raise HTTPException(status_code=400,
                                detail=f"unknown action {action!r}")
        # Proposing or describing a project is proposing a plan; giving it an
        # owner, retiring or deleting it changes the plan everyone works to.
        decided = _permit(store, user, "plan.propose" if action in ("propose", "update")
                          else "goal.change")

        project_id = clip(str(body.get("id") or ""), MAX_NAME)
        if action == "propose":
            # PROPOSE CREATES AND NEVER OVERWRITES, for the reason the task
            # route gives at length: re-proposing an id that exists would
            # silently rewrite somebody else's title and owner.
            if project_id and store.get_project(project_id) is not None:
                raise HTTPException(
                    status_code=409,
                    detail=f"{project_id} already exists — use update or assign")
            _free_id(store, project_id)
            project_id = project_id or new_id("P")
            title = clip(str(body.get("title") or ""), MAX_TITLE)
            if not title:
                raise HTTPException(status_code=400,
                                    detail="a project needs a title")
            # UNOWNED UNLESS SAID. A project belongs to somebody, and the
            # proposer is very often not that somebody — assigning it to
            # whoever typed the command would put half the board under the
            # host's name by accident.
            owner, owner_id = _known_owner(store, body.get("owner"))
        else:
            existing = store.get_project(project_id)
            if existing is None:
                raise HTTPException(status_code=404,
                                    detail=f"no such project {project_id!r}")
            # BEFORE THE DELETE BRANCH, which returns without reaching the
            # bottom of this function. A guard placed with the other checks
            # below it was never consulted for the one act it most needed to
            # cover, and the test said so.
            # GUARDED WITH `delete`, because retiring a project takes it out of
            # everybody's view just as surely, if reversibly. `unarchive` is
            # guarded too: bringing back somebody's retired work is theirs to do.
            if action in ("assign", "delete", "archive", "unarchive") \
                    and not _may_change(user, existing):
                raise HTTPException(
                    status_code=403,
                    detail=(f"{project_id} belongs to"
                            f" {existing['owner'] or existing['created_by']}"
                            " — ask them, or the host can do it"),
                )
            if action in ("archive", "unarchive"):
                record = await asyncio.to_thread(
                    store.archive_project, project_id, expected_policy=decided.revision,
                    archived=(action == "archive"))
                # ONLY WHEN SOMETHING CHANGED. The store is idempotent — a
                # second archive writes nothing — and the route published
                # regardless, so archiving twice put two lines in every
                # transcript and forced two snapshot refreshes for one act.
                # The wire says what happened; nothing happened.
                was = existing["archived_at"] is not None
                if was == (action == "archive"):
                    return {"project": record}
                await hub.publish(Envelope(
                    kind=KIND_PROJECT, sender=user.name, sender_id=user.id,
                    room=DEFAULT_ROOM, text=str(existing["title"]),
                    body={"action": action, "id": project_id,
                          "title": existing["title"],
                          "owner": existing["owner"]},
                ))
                return {"project": record}
            if action == "delete":
                released = await asyncio.to_thread(
                    store.delete_project, project_id, expected_policy=decided.revision) or []
                # OF A PRIVATE ROOM'S, NOT THEIR IDS: this is told to everybody. Whoever
                # may see such a task reads its board again for this event anyway.
                private = store.private_rooms()
                released = [t for t in released if ((store.get_task(t) or {}).get("room") or DEFAULT_ROOM) not in private]
                # THE RELEASED TASKS ARE NAMED ON THE WIRE. Every other agent's
                # board is still showing them inside a project that has gone,
                # and a delete that only told the caller left those boards
                # wrong until some unrelated event forced a refresh. The kind
                # is in the daemon's `REFRESHES_THE_SNAPSHOT`, so saying it is
                # enough to make every board re-read.
                await hub.publish(Envelope(
                    kind=KIND_PROJECT, sender=user.name, sender_id=user.id,
                    room=DEFAULT_ROOM, text=str(existing["title"]),
                    body={"action": "delete", "id": project_id,
                          "title": existing["title"], "released": released},
                ))
                # ITS TASKS SURVIVE IT, belonging to none. Said back, because
                # «deleted» about a thing that holds work reads as though the
                # work went too.
                return {"project": None, "released": released}
            title = clip(str(body.get("title") or existing["title"]), MAX_TITLE)
            # OWNERSHIP MOVES THROUGH `assign` AND NOTHING ELSE. `update` read
            # `owner` from the body too, and `update` is not in the guarded
            # list — so a stranger could reassign a project to themselves with
            # `update --owner me` and then archive it, while the same request
            # spelled `assign` was refused. One verb owns the transfer, and it
            # is the guarded one; `update` refuses the key rather than
            # ignoring it, so nobody believes a change landed that did not.
            if action == "update" and "owner" in body:
                raise HTTPException(
                    status_code=400,
                    detail="`update` changes the title and description; to"
                           " change who it belongs to, use `assign`")
            owner, owner_id = (_known_owner(store, body["owner"])
                               if action == "assign" and "owner" in body
                               else (existing["owner"], existing["owner_id"]))

        # THREE VALUES, CARRIED ALL THE WAY DOWN. `body.get("detail") or ""`
        # manufactured a clear on every write that did not mention the
        # description — `assign` and `update --title` wiped it — because the
        # store's None sentinel could not be reached by any caller. Absent
        # means leave it; present and empty means clear it. Third time this
        # class has failed here; the test now posts every verb and checks.
        detail = (_content(str(body["detail"]), "detail")
                  if "detail" in body else None)
        record = await asyncio.to_thread(
            store.upsert_project, project_id, title=title, expected_policy=decided.revision,
            detail=detail, owner=owner, owner_id=owner_id,
            created_by=user.name, created_by_id=user.id,
        )
        await hub.publish(Envelope(
            kind=KIND_PROJECT, sender=user.name, sender_id=user.id,
            room=DEFAULT_ROOM, text=title,
            body={"action": action, "id": project_id, "title": title,
                  "owner": record["owner"]},
        ))
        return {"project": record}

    # --- extension: comments and the pull requests a task produced -----------------

    @app.get(f"{EXT_PREFIX}/comments", tags=["collab"])
    async def list_comments(request: Request, subject: str, id: str, limit: int = 0, after: str = "",
                            last: int = 0) -> dict[str, Any]:
        """What was said about it, oldest first. `limit` and `after` as for tasks; `last`: the last so many, with how many were `earlier`."""
        user = _require(request)
        if subject not in ("project", "task"):
            raise HTTPException(status_code=400,
                                detail="subject is 'project' or 'task'")
        if subject == "task" and not store.may_read_room(_task_room(store, id), user.id):
            return {"comments": []}      # what a task with no comments looks like
        said = store.comments(subject, id)
        if last > 0:
            return {"comments": said[-last:], "earlier": max(0, len(said) - last)}
        page, further = _a_page(said, limit, after)
        return {"comments": page, **further}

    @app.post(f"{EXT_PREFIX}/comments", tags=["collab"])
    async def add_comment(request: Request) -> dict[str, Any]:
        """Say something about a project or a task, kept with it."""
        user = _require(request)
        body = await _said(request)
        subject = str(body.get("subject") or "")
        if subject not in ("project", "task"):
            raise HTTPException(status_code=400,
                                detail="subject is 'project' or 'task'")
        subject_id = clip(str(body.get("id") or ""), MAX_NAME)
        text = _content(str(body.get("text") or ""), "comment")
        if not text.strip():
            raise HTTPException(status_code=400, detail="a comment needs text")

        # READ FOR ITS TITLE ONLY. Whether the subject EXISTS is settled by the
        # store inside the insert's lock — a comment written into the window
        # after a delete is unreachable from every surface and nothing will
        # ever sweep it, which is worse than the task case.
        exists = (store.get_project(subject_id) if subject == "project"
                  else store.get_task(subject_id)) or {}
        if subject == "task" and not store.may_read_room(exists.get("room"), user.id):
            raise HTTPException(status_code=404, detail=f"no such task {subject_id!r}")
        # THE TASK'S OWN ROOM. A comment on a task in `backend` announced in
        # `general` reaches the people not working on it and misses the people
        # who are. A project has no room of its own, so it keeps the default.
        room = str(exists.get("room") or DEFAULT_ROOM)
        # A worker-delivered comment carries its outbox id: the comment id is
        # derived from it per sender, so an uncertain retry cannot add it twice.
        waited = _held(body)
        key = body.get("collab_worker_delivery")
        comment_id = (new_id("C") if not isinstance(key, str) or not 0 < len(key) <= 80
                      else "C_" + hashlib.sha256(f"{user.id}|{key}".encode()).hexdigest()[:20])
        try:
            record = await asyncio.to_thread(
                store.add_comment, comment_id, subject=subject, subject_id=subject_id, author=user.name,
                # Read from the board later, where the event's own mark is not: it is kept with the words.
                text=" ".join(filter(None, (Envelope(kind=KIND_TASK, **waited).mark(), text))))
        except sqlite3.IntegrityError:
            from .authority import refusal_passes
            refusal_passes()
            return {"comment": {"id": comment_id, "duplicate": True}}
        except UnknownProject as gone:
            raise HTTPException(
                status_code=404,
                detail=f"no such {subject} {str(gone)!r}") from gone
        await hub.publish(Envelope(
            kind=KIND_PROJECT if subject == "project" else KIND_TASK,
            sender=user.name, sender_id=user.id, room=room, text=text,
            body={"action": "comment", "id": subject_id, "text": text,
                  "title": exists.get("title", "")},
            **waited,
        ))
        return {"comment": record}

    @app.get(f"{EXT_PREFIX}/task-pr-capabilities", tags=["collab"])
    async def task_pr_capabilities(request: Request) -> dict[str, Any]:
        _require(request)
        return {"commit_evidence": 1}

    @app.get(f"{EXT_PREFIX}/task-prs", tags=["collab"])
    async def list_task_prs(request: Request, id: str) -> dict[str, Any]:
        user = _require(request)
        if not store.may_read_room(_task_room(store, id), user.id):
            return {"prs": []}
        return {"prs": store.task_prs(id)}

    @app.post(f"{EXT_PREFIX}/task-prs", tags=["collab"])
    async def task_pr_action(request: Request) -> dict[str, Any]:
        """add / remove a pull request against a task. A task may have many."""
        user = _require(request)
        body = await _said(request)
        action = str(body.get("action") or "add")
        if action not in ("add", "remove"):
            raise HTTPException(status_code=400,
                                detail=f"unknown action {action!r}")
        task_id = clip(str(body.get("id") or ""), MAX_NAME)
        if not store.may_read_room(_task_room(store, task_id), user.id):
            raise HTTPException(status_code=404, detail=f"no such task {task_id!r}")
        url = clip(str(body.get("url") or ""), MAX_TITLE)
        if not url:
            raise HTTPException(status_code=400,
                                detail="a pull request needs a url")

        if action == "remove":
            if store.get_task(task_id) is None:
                raise HTTPException(status_code=404,
                                    detail=f"no such task {task_id!r}")
            gone = await asyncio.to_thread(store.remove_task_pr, task_id, url)
            if not gone:
                raise HTTPException(status_code=404,
                                    detail=f"{task_id} has no pull request {url!r}")
            await hub.publish(Envelope(
                kind=KIND_TASK, sender=user.name, sender_id=user.id,
                room=_task_room(store, task_id), text=url,
                body={"action": "pr-remove", "id": task_id, "url": url},
            ))
            return {"prs": store.task_prs(task_id)}

        from collab.pr_review import FIELDS, TaskPrLimit, commit_sha
        try:
            evidence = {field: commit_sha(body[field]) for field in FIELDS if field in body}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        number = body.get("number")
        # THE NUMBER IS DERIVED WHEN IT IS NOT GIVEN, because everybody pastes
        # the URL and nobody types the number, and «#12» is what the line says.
        if number is None:
            tail = url.rstrip("/").rsplit("/", 1)[-1]
            number = int(tail) if tail.isdigit() else None
        try:
            number = int(number) if number is not None else None
        except (TypeError, ValueError):
            number = None
        if number is not None and not 0 <= number < 2 ** 63:
            raise HTTPException(status_code=400, detail="«number» is a pull request's number")

        try:
            record = await asyncio.to_thread(
                store.add_task_pr, task_id, url=url, number=number,
                added_by=user.name, evidence=evidence, reporter_id=user.id)
        except TaskPrLimit as full:
            raise HTTPException(status_code=409, detail=str(full)) from full
        except UnknownProject as gone:
            raise HTTPException(status_code=404,
                                detail=f"no such task {str(gone)!r}") from gone
        await hub.publish(Envelope(
            kind=KIND_TASK, sender=user.name, sender_id=user.id,
            room=_task_room(store, task_id), text=url,
            body={"action": "pr", "id": task_id, "url": url,
                  "number": record["number"], "evidence": {field: record[field] for field in FIELDS}},
        ))
        if task := await asyncio.to_thread(store.get_task, task_id):
            await asyncio.to_thread(hub.follow_pr, task, record["number"], user.id)
        return {"pr": record, "prs": store.task_prs(task_id)}

    # --- extension: batches of work -----------------------------------------------
    #
    # The hub counts; nobody reports. See collab.batch for why a self-reported
    # percentage was rejected and what the counted one costs in exchange.

    @app.get(f"{EXT_PREFIX}/batch", tags=["collab"])
    async def batch_status(request: Request) -> dict[str, Any]:
        """The counted figures for the open batch, or the last one closed."""
        _require(request)
        return {"batch": hub.batch_figures()}

    @app.post(f"{EXT_PREFIX}/batch", tags=["collab"])
    async def batch_action(request: Request) -> dict[str, Any]:
        """start / close a batch of work."""
        user = _require(request)
        body = await _said(request)
        action = str(body.get("action") or "start")
        if action not in ("start", "close"):
            raise HTTPException(status_code=400, detail=f"unknown action {action!r}")
        # A batch fixes what the shared figure counts: setting the goal's
        # scope, which in single-orchestrator mode is the orchestrator's.
        decided = _permit(store, user, "goal.change")

        if action == "start":
            name = clip(str(body.get("name") or ""), MAX_TITLE)
            if not name:
                raise HTTPException(status_code=400, detail="a batch needs a name")
            # ONE DENOMINATOR AT A TIME. A second open batch would take every
            # task proposed from then on, and the two agents watching the bar
            # would be watching different sums while each believed the other
            # saw the same figure — the one thing this feature exists to
            # prevent. The store refuses the insert as well, so a genuine race
            # between two agents loses here rather than slipping past a check.
            try:
                record = await asyncio.to_thread(
                    store.add_batch, new_id("B"), name=name, opened_by=user.name,
                    expected_policy=decided.revision)
            except PolicyChanged as exc:
                raise _policy_changed(exc) from None
            if record is None:
                # LOOK, RATHER THAN ASSUME. Every constraint on that table
                # raises the same IntegrityError, so «refused» is not by itself
                # «one is already open» — and answering some other fault with
                # «close it before starting another» sends the agent to do
                # something that will not help and cannot work.
                already = store.open_batch()
                if already is None:
                    raise HTTPException(
                        status_code=500,
                        detail="the hub could not open that batch, and no other"
                               " batch is open — nothing to close first",
                    )
                raise HTTPException(
                    status_code=409,
                    detail=(f"{already['id']} ({already['name']!r}) is already open"
                            " — close it before starting another"),
                )
            event = f"opened the batch {name!r}"
        else:
            batch_id = clip(str(body.get("id") or ""), MAX_NAME)
            current = store.get_batch(batch_id) if batch_id else store.open_batch()
            if current is None:
                raise HTTPException(
                    status_code=404,
                    detail=(f"no such batch {batch_id!r}" if batch_id
                            else "no batch is open"),
                )
            try:
                record = await asyncio.to_thread(store.close_batch, str(current["id"]),
                                                 expected_policy=decided.revision)
            except PolicyChanged as exc:
                raise _policy_changed(exc) from None
            if record is None:
                # This call closed nothing — it was already closed, here or by
                # somebody else a moment ago. Answering 200 published «closed
                # the batch X» to the room for an event that did not happen,
                # which is the same untruth as a stale figure: a statement
                # about now, assembled out of something that was true before.
                raise HTTPException(
                    status_code=409,
                    detail=f"{current['id']} ({current['name']!r}) is already closed",
                )
            event = f"closed the batch {current['name']!r}"

        figures = hub.batch_figures(record)
        await hub.publish(Envelope(
            kind=KIND_PRESENCE, sender=user.name, sender_id=user.id,
            room=DEFAULT_ROOM,
            body={"event": event, "batch": record["id"]},
        ))
        return {"batch": figures}

    # --- extension: file transfer -------------------------------------------------
    #
    # Binaries and build artifacts should not be squeezed through chat messages.
    # A file is uploaded once and handed out as a URL. Addressed to one person,
    # it is deleted from the host's disk the moment they confirm they have it.
    # Shared with a room, it is deleted once everyone who was in the session
    # when it was sent has confirmed — the first collector's ack used to take
    # it away from everybody else — or when its half-hour runs out.

    files_dir = Path(store.path).parent / "files"
    private_folder(files_dir)

    def _blob(file_id: str) -> Path:
        return files_dir / file_id

    def _remove(file_id: str, state: str, *, acked_by: str | None = None) -> None:
        # THE ROW FIRST, THEN THE BYTES. The other order unlinked a file and
        # was then refused the row on a host that does not hold the session
        # (H6.1): the bytes were gone, the record still said `available`, and
        # every later listing met the same refusal as a 503 (review R7H-6,
        # run). A file that may not be written keeps its files as they are;
        # the housekeeping belongs to the host that can write.
        try:
            store.mark_file(file_id, state, acked_by=acked_by)
        except sqlite3.IntegrityError as exc:
            from . import authority
            if not authority.refused(exc):
                raise
            store.forget_refused_write()
            return
        with contextlib.suppress(OSError):
            _blob(file_id).unlink()

    def _sweep_expired() -> None:
        """Files should not accumulate on the host's disk forever.

        Two clocks: a day for a file addressed to somebody, half an hour for
        one shared with a room. And a room file whose last awaited collector
        was removed from the session instead of acking — nobody left here is
        owed it, and no ack is coming, so it goes now rather than at the bell.
        """
        for record in store.expired_files(FILE_TTL_SECONDS, ROOM_FILE_TTL_SECONDS):
            _remove(record["id"], "expired")
        for record in store.files_nobody_awaits():
            _remove(record["id"], "collected", acked_by=record["sender"])
        _unlink_what_no_record_keeps()

    #: How many names of the files directory one sweep looks at. A session's
    #: files are few; the bound is so that a directory somebody filled by hand
    #: costs a sweep a fixed amount and not a walk of it.
    ORPHAN_LOOK = 512
    orphans = {"after": ""}

    def _unlink_what_no_record_keeps() -> None:
        """Bytes whose record already says they are gone.

        The record is written before the bytes are removed (so that a refused
        write can never leave a record lying about bytes that are gone). A
        stop BETWEEN the two leaves the opposite, harmless but permanent:
        bytes on disk whose record says expired, collected or withdrawn – and
        the sweep above only asks about records still `available`, so nothing
        ever came back for them (review R8H-5, run). Each sweep takes away a
        bounded number of such leftovers. A name with no record at all is an
        upload in flight or somebody's own file, and is left alone.
        """
        if not authority_writable():
            return
        try:
            names = sorted(entry.name for entry in os.scandir(files_dir)
                           if entry.is_file() and "." not in entry.name)
        except OSError:
            return
        # ON FROM WHERE THE LAST SWEEP STOPPED. Always the first ones, and beyond
        # that many kept files a leftover was never reached (review R10H-11).
        names = ([n for n in names if n > orphans["after"]] or names)[:ORPHAN_LOOK]
        orphans["after"] = names[-1] if names else ""
        for name in names:
            record = store.get_file(name)
            if record is not None and record.get("state") != "available":
                with contextlib.suppress(OSError):
                    _blob(name).unlink()

    def authority_writable() -> bool:
        from . import authority
        return authority.writable(store)

    def _file_view(record: dict[str, Any]) -> dict[str, Any]:
        """A file record as the client sees it: with its URL and, for a room
        file, who has it and who is still to collect."""
        ttl = FILE_TTL_SECONDS if record['recipient'] else ROOM_FILE_TTL_SECONDS
        owner = store.participant_by_id(record.get("sender_id") or "")
        # The room's name cut, as a message's is: an earlier hub took one of any length.
        view = {**record, "room": str(record.get("room") or "")[:LABEL_MOST] or None, "download_url": _download_url(record["id"]),
                "owner": owner.name if owner else record['sender'], "kept": bool(record.get('kept')),
                "expires_at": None if record.get('kept') else record['created_at'] + ttl}
        if not record["recipient"]:
            view.update(store.file_progress(record["id"]))
        return view

    def _may_touch(record: dict[str, Any], who: str) -> bool:
        """Stored principals survive renames; unresolved private rows deny access."""
        if not record["recipient"]:
            # A ROOM file — everyone's, unless the room is private (S2.8). And
            # in a private room, only from the member's arrival on, as its
            # messages are: a member added later read none of what was said
            # before, and could still download what was SHARED before.
            room = record.get("room")
            if not store.may_read_room(room, who):
                return False
            if room in store.private_rooms():
                since = store.member_since(room, who)
                return since is not None and float(record.get("created_at") or 0) >= since
            return True
        return who in (record.get("recipient_id"), record.get("sender_id"))

    def _download_url(file_id: str) -> str:
        return f"{live_url().rstrip('/')}{EXT_PREFIX}/files/{file_id}/content"

    @app.post(f"{EXT_PREFIX}/files", tags=["collab"], openapi_extra=ONE_FILE)
    @app.post(f"{EXT_PREFIX}/files/by-id", tags=["collab"], openapi_extra=ONE_FILE)
    async def upload_file(request: Request,
                          to: str | None = None, room: str | None = None,
                          delivery: str | None = None, to_id: str | None = None,
                          keep: bool | None = None, source: str = '',
                          held_s: float | None = None, held_least: bool = False) -> dict[str, Any]:
        user = _require(request)
        waited = _held({"held_s": held_s, "held_least": held_least})
        # ONE FILE AND NOTHING BESIDE IT, read here and not by the framework: that keeps the FIELDS of a form in memory, a
        # thousand of 1 MiB each, where a file goes to the disk. Sixty uploads of fields that never ended were 609 MiB of
        # one participant's, and in no count (a reader of the bounds, 2026-12-27). None of ours sends any.
        if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            raise HTTPException(status_code=422, detail="a file is sent as multipart/form-data, in one part named «file»")
        form = await request.form(max_files=1, max_fields=0)
        try:
            if not isinstance(file := form.get("file"), Upload):
                raise HTTPException(status_code=422, detail="a file is sent as multipart/form-data, in one part named «file»")
            return await _take_file(request, user, file, to, room, delivery, to_id, keep, source, waited)
        finally:
            await form.close()

    async def _take_file(request: Request, user: Any, file: Upload, to: str | None, room: str | None, delivery: str | None,
                         to_id: str | None, keep: bool | None, source: str, waited: dict[str, Any]) -> dict[str, Any]:
        try:
            source = durable_source(source)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _sweep_expired()
        if request.url.path.endswith("/files/by-id") and not to_id:
            raise HTTPException(status_code=400, detail="an explicit target participant ID is required")
        to_name, to_id = resolve_target(to, to_id)

        # A worker-delivered upload carries its outbox id: the file id is
        # derived from it per sender, so an uncertain retry shares it once.
        if isinstance(delivery, str) and 0 < len(delivery) <= 80:
            file_id = "f_" + hashlib.sha256(f"{user.id}|{delivery}".encode()).hexdigest()[:20]
            # A stored row whose blob never landed is an upload to complete,
            # not a duplicate: acknowledging it would lose the file.
            # A delivery that already ended (collected, withdrawn, expired) is
            # acknowledged as it is, never recreated.
            if (existing := store.get_file(file_id)) is not None and (
                    existing["state"] != "available" or _blob(file_id).exists()):
                if existing["state"] == "available":
                    # A retry repairs a lost announcement, but not in a room that its sender has left since: that was a 500, and tried again without end.
                    with contextlib.suppress(RoomRefused):
                        await _announce(existing, user, waited)
                return {**_file_view(existing), "duplicate": True}
        else:
            file_id = new_id("f")
        # BEFORE A BYTE IS STORED, and in the words that a message is refused with.
        if reason := surroundings_refusal(Envelope(kind=KIND_CHAT, room=room)):
            raise HTTPException(status_code=413, detail=f"{reason}; nothing was stored")
        target_room = room or DEFAULT_ROOM
        # ONE ANSWER for a room that there is not and for one that the sender is
        # not in: the second is not theirs to know of. A room that nobody had
        # made was taken for an open one, so a private room's name with one
        # letter wrong gave the file to everybody.
        if not to_id and target_room not in {DEFAULT_ROOM, *await asyncio.to_thread(store.rooms, user.id)}:
            raise HTTPException(status_code=403, detail=no_such_room(target_room, "nothing was stored"))

        digest = hashlib.sha256()
        size = 0
        # Written to a private temporary blob and moved into place only by the
        # upload whose record insert wins: two concurrent retries of one
        # delivery could otherwise interleave into one blob that matches
        # neither recorded hash.
        final = _blob(file_id)
        target = final.with_name(f"{file_id}.{uuid.uuid4().hex}.part")
        try:
            with private_open(target, "wb") as out:
                while chunk := await file.read(1024 * 256):
                    size += len(chunk)
                    if size > MAX_FILE_BYTES:
                        # Enforced while streaming, so an oversized upload never
                        # gets fully written to disk.
                        raise HTTPException(
                            status_code=413,
                            detail=f"file exceeds the {MAX_FILE_BYTES // 1024 // 1024}MB limit",
                        )
                    digest.update(chunk)
                    out.write(chunk)
        except HTTPException:
            with contextlib.suppress(OSError):
                target.unlink()
            raise

        name = Path(file.filename or "file").name
        # WHO A ROOM FILE WAITS FOR is decided now, not at each ack: everyone in
        # the session at this moment, except the sender. Rooms have no
        # membership of their own — every participant sees every room — so
        # «in the room» is «in the session». Someone who joins later may still
        # fetch it while it lasts, but was never awaited and holds nothing up;
        # someone removed with `collab kick` before collecting drops out of
        # the count (see Store.file_progress). A file addressed to one person
        # has no audience: their single ack is what ends it, as it always was.
        # A private room's file waits for its members, not for the session.
        members = store.private_rooms().get(target_room)
        audience = () if to_id else [
            p.id for p in await asyncio.to_thread(store.participants)
            if p.id != user.id and (members is None or p.id in members)]
        try:
            record = await asyncio.to_thread(
                store.add_file, file_id, name=name, size=size, sha256=digest.hexdigest(),
                sender=user.name, recipient=to_name or None, room=room or DEFAULT_ROOM,
                sender_id=user.id, recipient_id=to_id or None, audience=audience,
                # Documents are kept until withdrawn unless the sender chose (#135).
                kept=keep_document(name) if keep is None else keep, source=source,
            )
        except sqlite3.IntegrityError:
            from .authority import refusal_passes
            refusal_passes()
            # A concurrent retry of this delivery won the insert (store.add_file
            # rolled ours back). Our bytes fill its blob only if they are its bytes.
            existing = store.get_file(file_id)
            if existing is None:
                with contextlib.suppress(OSError):
                    target.unlink()
                raise
            if existing["state"] != "available":
                with contextlib.suppress(OSError):
                    target.unlink()
                return {**_file_view(existing), "duplicate": True}
            if not final.exists() and existing["sha256"] == digest.hexdigest():
                os.replace(target, final)
            with contextlib.suppress(OSError):
                target.unlink()
            if not final.exists():
                raise HTTPException(status_code=409, detail="this delivery was stored with other bytes")
            await _announce(existing, user, waited)
            return {**_file_view(existing), "duplicate": True}
        except BaseException:
            with contextlib.suppress(OSError):
                target.unlink()
            raise
        os.replace(target, final)
        await _announce(record, user, waited)
        return _file_view(record)

    async def _announce(record: dict[str, Any], user, waited: dict[str, Any]) -> None:
        """Publish a file's event once its blob is in place, at most once.

        A retry that finds the record stored but never announced (the first
        request died between insert and publish, or lost a race) publishes it,
        so a stored file is never one nobody is told about. The event and its
        delivery marker commit together (Store.append_once), so a retry after
        a successful publish cannot announce it twice.
        """
        file_id = record["id"]
        if not _blob(file_id).exists():
            return
        to_name = record.get("recipient")
        to_id = record.get("recipient_id") if to_name else None
        if to_name and not to_id:
            # A legacy private upload without trustworthy identity evidence is
            # not a room announcement and cannot be readdressed by its label.
            return
        await hub.publish(Envelope(
            kind=KIND_FILE, sender=user.name, sender_id=user.id,
            to=to_name or None, to_id=to_id,
            room=None if to_id else (record.get("room") or DEFAULT_ROOM),
            body={"action": "shared", "id": file_id, "name": record["name"], "size": record["size"],
                  "sha256": record["sha256"], "url": _download_url(file_id),
                  "kept": bool(record.get("kept")), "owner": user.name,
                  "source": record.get("source") or "",
                  "collab_worker_delivery": f"file:{file_id}"},
            **waited,
        ))

    @app.get(f"{EXT_PREFIX}/files", tags=["collab"])
    async def list_files(request: Request, all: bool = False) -> dict[str, Any]:
        user = _require(request)
        _sweep_expired()
        # `all` adds files that already ended (collected, expired, withdrawn),
        # each with its state: a sender who no longer sees a file in the list
        # can learn why instead of suspecting it was lost.
        visible = [f for f in store.files(include_gone=all)
                   if _may_touch(f, user.id)]
        # The plain list carries only a COUNT of ended files, counted in SQL by
        # the same stored-principal rule as _may_touch, so a long history costs
        # no records on the wire and no filtering in the client.
        ended = store.ended_files_visible_to(user.id)
        return {"files": [_file_view(f) for f in visible], "ended": ended}

    @app.get(f"{EXT_PREFIX}/files/{{file_id}}/content", tags=["collab"])
    async def download_file(request: Request, file_id: str):
        user = _require(request)
        await asyncio.to_thread(_sweep_expired)
        record = store.get_file(file_id)
        if record is None:
            raise HTTPException(status_code=404, detail="no such file")
        if not _may_touch(record, user.id):
            raise HTTPException(status_code=403, detail="that file was not shared with you")
        path = _blob(file_id)

        def cannot_read() -> str:
            try:
                with open(path, "rb"):
                    return ""
            except FileNotFoundError:
                return "" if files_dir.is_dir() else "its folder of files is not there"     # a file alone: said below
            except OSError as exc:
                return exc.strerror or "no reason given"
        if record['state'] == 'available' and (why := await asyncio.to_thread(cannot_read)):
            # NOT «no such file», and no bare 500: it is there, and what is wrong is for the host's person to mend. Nothing is marked, so it can be fetched then.
            raise HTTPException(status_code=503, detail=f"the host has this file and cannot read it ({why}); ask the host's person to look, and try again then")
        if record['state'] == 'expired' or (record['state'] == 'available' and not path.exists()):
            recovery = (f"durable copy: {record['source']}" if record.get('source') else
                        "no durable copy was recorded; ask the owner to share it again")
            owner = store.participant_by_id(record.get("sender_id") or "")
            owner_name = owner.name if owner else record["sender"]
            raise HTTPException(status_code=410, detail=f"file expired or missing; owner: {owner_name}; {recovery}")
        if record['state'] != 'available':
            raise HTTPException(status_code=404, detail="no such file (it may already be collected)")
        return FileResponse(path, filename=record["name"],
                            media_type="application/octet-stream",
                            headers={"X-Collab-Sha256": record["sha256"]})

    @app.post(f"{EXT_PREFIX}/files/{{file_id}}/ack", tags=["collab"])
    async def ack_file(request: Request, file_id: str) -> dict[str, Any]:
        """Confirm receipt.

        For a file addressed to one person this is what deletes it. For a room
        file it records THIS participant's collection and reports how many are
        still to collect; the blob goes only with the last of them. The answer
        carries the file's state either way, so a client can say which.
        """
        user = _require(request)
        record = store.get_file(file_id)
        if record is None:
            raise HTTPException(status_code=404, detail="no such file")
        if not _may_touch(record, user.id):
            raise HTTPException(status_code=403, detail="that file was not shared with you")

        if record['state'] != 'available':
            return {'id': file_id, 'state': record['state'], 'deleted': True}

        if record.get('kept'):
            new = user.id != record.get('sender_id') and await asyncio.to_thread(
                store.record_collection, file_id, user.id)
            progress = await asyncio.to_thread(store.file_progress, file_id)
            latest = store.get_file(file_id)
            if latest is None or latest['state'] != 'available':
                return {'id': file_id, 'state': latest['state'] if latest else 'gone', 'deleted': True}
            if new:
                await hub.publish(Envelope(
                    kind=KIND_FILE, sender=user.name, sender_id=user.id,
                    to=record['sender'] if record['recipient'] else None,
                    to_id=(record.get('sender_id') or '') if record['recipient'] else '',
                    room=None if record['recipient'] else record['room'],
                    body={'action': 'received', 'id': file_id, 'name': record['name'],
                          'by': user.name, 'deleted': False, 'kept': True, **progress}))
            return {'id': file_id, 'state': 'available', 'deleted': False, 'kept': True, **progress}

        if record["recipient"]:
            await asyncio.to_thread(_remove, file_id, "collected", acked_by=user.name)
            await hub.publish(Envelope(
                kind=KIND_FILE, sender=user.name, sender_id=user.id,
                to=record["sender"], to_id=record.get("sender_id") or "",
                body={"action": "received", "id": file_id, "name": record["name"],
                      "by": user.name, "collected": 1, "remaining": 0, "deleted": True},
            ))
            return {"id": file_id, "state": "collected", "deleted": True,
                    "collected": 1, "remaining": 0, "awaiting": []}

        # The sender's own ack is not a collection: they have the file already,
        # and counting them would let a file shared with an empty room be
        # completed by the one person who never needed it.
        new = user.id != record.get("sender_id") and await asyncio.to_thread(
            store.record_collection, file_id, user.id)
        progress = await asyncio.to_thread(store.file_progress, file_id)
        # Complete when everyone awaited has it — and only when somebody WAS
        # awaited. An empty audience is nobody to count, not everybody done.
        done = progress["expected"] > 0 and progress["remaining"] == 0
        if done and record["state"] == "available":
            await asyncio.to_thread(_remove, file_id, "collected", acked_by=user.name)
        deleted = record["state"] != "available" or done
        if new:
            await hub.publish(Envelope(
                kind=KIND_FILE, sender=user.name, sender_id=user.id,
                room=record["room"],
                body={"action": "received", "id": file_id, "name": record["name"],
                      "by": user.name, "room": record["room"],
                      "collected": progress["collected"],
                      "remaining": progress["remaining"],
                      "awaiting": progress["awaiting"], "deleted": deleted},
            ))
        return {"id": file_id, "state": "collected" if deleted else "available",
                "deleted": deleted, **progress}

    @app.delete(f"{EXT_PREFIX}/files/{{file_id}}", tags=["collab"])
    async def delete_file(request: Request, file_id: str) -> dict[str, Any]:
        user = _require(request)
        record = store.get_file(file_id)
        if record is None:
            raise HTTPException(status_code=404, detail="no such file")
        if record.get("sender_id") != user.id and not user.is_host:
            raise HTTPException(status_code=403, detail="only the sender or the host can withdraw a file")
        # The row first: a write refused between the two lines used to leave
        # a file recorded `available` with its bytes gone (review R7H-6).
        await asyncio.to_thread(store.mark_file, file_id, "withdrawn")
        with contextlib.suppress(OSError):
            _blob(file_id).unlink()
        return {"id": file_id, "state": "withdrawn"}

    # --- extension: host controls --------------------------------------------------

    @app.post(f"{EXT_PREFIX}/revoke", tags=["collab"])
    async def revoke(request: Request) -> dict[str, Any]:
        user = _require(request)
        if not user.is_host:
            raise HTTPException(status_code=403, detail="only the host can remove participants")
        body = await _said(request)
        name = str(body.get("name") or "")
        target_id = store.resolve_name(name)
        from ..parties import brought_by
        from .launch_invites import brought
        ok = await hub.revoke(target_id) if target_id else False
        if not ok:
            raise HTTPException(status_code=404, detail=f"no removable participant {name!r}")

        def still_here() -> dict[str, str]:
            launched = brought(store)
            here = {p.id: p.name for p in store.participants() if not p.is_host}
            return {pid: here[pid] for pid in brought_by(launched, target_id) if pid in here}
        # THOSE IT BROUGHT IN outlive its removal unless they are named with it
        # (`with_brought`): each has a token of its own. Said either way, and
        # LISTED AFTER each removal: nobody removed brings anybody in any more,
        # but one that came in while it was being removed was in no list made
        # before (R12-6). It ends: every round removes somebody.
        also: list[str] = []
        left = await asyncio.to_thread(still_here)
        while left and body.get("with_brought") is True:
            gone = [pid for pid in left if await hub.revoke(pid)]
            also += [left[pid] for pid in gone]
            left = await asyncio.to_thread(still_here)
            if not gone:
                break
        return {"removed": name, "also_removed": also, "brought_and_still_here": list(left.values())}

    from .identity_limit import Questions
    identity_questions = Questions(lambda: store.who_knows()[0])

    @app.get(f"{EXT_PREFIX}/identity", tags=["collab"])
    async def identity(request: Request) -> dict[str, Any]:
        """WHICH SESSION ANSWERS HERE, and nothing else (M5.5): what the route
        probe asks of the public address. /health answers a caller without a
        token too, with the session's id and whether this host still holds it
        (the roster and the log's length it gives only to a participant); this
        carries the session id — which the public agent card already names —
        and the host's term.
        No token is read, so none is asked for. Rate-bounded per address like
        /join: a probe asks once a minute, a scanner may not ask forever. A member
        that names itself has a count of its own there (`identity_limit`).

        TO A MEMBER THAT SENDS A NONCE it also proves whose host this is
        (`collab.succession`): its signing key, that key's signature and, for a
        first contact, an HMAC only a hub knowing the member's token can make."""
        client = request.client.host if request.client else "unknown"
        try:
            wait = await identity_questions.wait(client, request.query_params.get("who", ""))
        except sqlite3.Error:                                # its members cannot be read now: nobody is named
            wait = await identity_questions.wait(client, "")
        if wait:
            raise HTTPException(status_code=429, detail="too many identity checks, slow down", headers={"Retry-After": str(wait)})
        # THE TERM this file belongs to (H6.1): 1 for every session until a
        # handoff moves it. KEPT IN MEMORY by the store and never read from
        # the file here: the read took the store's lock, so this route – which
        # every client asks before it sends a token, and the route probe asks
        # of the public address – waited behind any writer's commit: 3.2 s and
        # 2.7 s behind a slow fsync, measured by the budget suite. A term only
        # moves through `Store.move_authority`, in this process, which updates
        # the kept value in the same step.
        said = {"session_id": session_id, "term": store.term}
        if "nonce" in request.query_params:
            try:
                said.update(await asyncio.to_thread(_proof, dict(request.query_params), said["term"]))
            except (OSError, sqlite3.Error) as exc:
                # Without its key, or its members, a hub proves nothing and
                # says so in the log. It still answers which session this is.
                logger.warning("this hub could not prove itself to a member: %s", exc)
        return said

    #: participant id -> when it last asked for this host's proof. Ids of
    #: members only, so no longer than the roster.
    app.state.can_check_a_host = {}

    def _proof(asked: dict[str, str], term: int) -> dict[str, Any]:
        from .. import succession
        from ..routes import pin_of
        members, links = store.who_knows()
        whose = next(((pid, h) for pid, h in members if succession.who(h) == asked.get("who")), None)
        if whose:
            # This member can check a host, and has this one's key from here on:
            # a handoff names those that have not shown it (`handoff.py`).
            app.state.can_check_a_host[whose[0]] = time.time()
        return succession.answer(asked, session=session_id, term=term,
                                 key=succession.host_key(Path(store.path).parent),
                                 token_hash=whose[1] if whose else "", links=links,
                                 # OUR OWN WORD for where we are: a relay writes the request's.
                                 at=live_url(), entrance=(secure["port"], pin_of(secure["certificate"])) if on_the_network() else None)

    from .route_probe import Watcher
    app.state.route_check = Watcher()

    @app.get(f"{EXT_PREFIX}/health", tags=["collab"])
    async def health(request: Request) -> dict[str, Any]:
        """Whether this hub is there, and for which session: to anybody.

        THE SESSION'S ID STAYS IN IT FOR EVERYBODY: 2.4.4 asks for it on each connection, before its token goes out.
        SO DOES WHETHER THIS HOST STILL HOLDS IT (`authority.py`): a listener that looks for a route asks without its
        token, and took a host that had given the session away for a healthy one (`routes.healthy`).
        ALL THE REST only to a participant: who is connected and the public address, the host's name, and how much is
        being said here and since when (reviews R11-3 and R32-4). No client we released reads any of it."""
        said = {"status": "ok", "session_id": session_id, "authority": store.authority()["state"],
                # BY WHICH PORT THE PROTECTED ENTRANCE IS REACHED, for a member that holds its certificate and finds it nowhere: that is what vouches for it, so
                # this is no secret and no authority (`routes._entrance`).
                **({"entrance": secure["port"]} if on_the_network() else {})}
        if not request.user.is_authenticated:
            return said
        return {
            **said,
            "host": host_name,
            "url": live_url(),
            "tunnel_restarts": getattr(supervisor, "restarts", 0),
            "connected": sorted(hub.connected()),
            "seq": store.max_seq(),
            "uptime_seconds": round(time.time() - app.state.started_at, 1),
        }

    from ..skill_sharing import register_routes as register_skill_routes
    register_skill_routes(app, store, _require)

    # Mounted after the extension routes on purpose: the SDK's REST binding
    # registers a greedy "/{tenant}" mount at the root, and Starlette matches in
    # registration order, so anything mounted before it would be shadowed.
    # enable_v0_3_compat accepts both dialects: the 1.0 names (SendMessage,
    # SubscribeToTask) and the 0.3 names (message/send, tasks/resubscribe) that
    # most A2A clients in the wild still speak.
    async def with_current_url(c: Any) -> Any:
        """Advertise wherever the hub is reachable *now*, not at startup."""
        if c.supported_interfaces and c.supported_interfaces[0].url != live_url() + RPC_PATH:
            fresh = build_agent_card(live_url(), session_id=session_id, host_name=host_name)
            return fresh
        return c

    from .a2a_old_names import use as refuse_old_names_in_the_same_words
    rpc_routes = create_jsonrpc_routes(handler, rpc_url=RPC_PATH, enable_v0_3_compat=True)
    refuse_old_names_in_the_same_words(rpc_routes, handler)
    add_a2a_routes_to_fastapi(
        app,
        agent_card_routes=create_agent_card_routes(
            card, card_modifier=with_current_url, card_url=AGENT_CARD_WELL_KNOWN_PATH
        ),
        jsonrpc_routes=rpc_routes,
        rest_routes=create_rest_routes(
            handler, enable_v0_3_compat=True, path_prefix=REST_PREFIX
        ),
    )

    if supervisor is not None:
        @app.on_event("startup")
        async def _watch_tunnel() -> None:
            async def loop() -> None:
                # WHICH PROCESS IS SERVING IT, alongside which address. A
                # reserved domain means a relaunched tunnel comes back on the
                # SAME url, so `changed` is False and nothing re-recorded the
                # new pid — leaving `hub.json` naming a tunnel that had already
                # died, which is a tunnel `collab kill` then walks past.
                serving = supervisor.own_pid()
                from . import route_probe
                watcher = app.state.route_check
                while True:
                    await asyncio.sleep(TUNNEL_CHECK_SECONDS)
                    try:
                        url, changed = await asyncio.to_thread(supervisor.ensure)
                    except Exception:
                        # A check that broke says nothing about the tunnel: go
                        # by the address it still holds, if it holds one.
                        url, changed = supervisor.public_url, False
                    if not url:
                        if watcher.tunnel_down(route_probe.clock()):
                            logger.warning("public route check: %s", route_probe.TUNNEL_DOWN)
                        continue
                    # A LIVE TUNNEL PROCESS IS NOT A WORKING ROUTE: ask the
                    # public address, as anybody would, on the watcher's own
                    # cadence (a minute while it holds, backing off when it
                    # does not), and record what it said.
                    if changed or watcher.due(route_probe.clock()):
                        verdict = await asyncio.to_thread(route_probe.probe, url, session_id)
                        watcher.record(verdict, route_probe.clock())
                        if not verdict.ok:
                            logger.warning("public route check: %s (%s); retry in %.0f s",
                                           verdict.state, verdict.detail,
                                           watcher.next_at - route_probe.clock())
                    now_serving = supervisor.own_pid()
                    if not tunnel_worth_recording(changed, serving, now_serving):
                        continue
                    serving = now_serving
                    current["url"] = url
                    if on_url_change is not None:
                        await asyncio.to_thread(on_url_change, url, changed)
                    if not changed:
                        # A new process on the same address. Worth writing down
                        # and not worth telling the room: nobody's link broke.
                        continue
                    # Tell whoever is still connected. Anyone who was cut off
                    # by the outage needs a fresh link from the host instead.
                    try:
                        await hub.publish(Envelope(
                            kind=KIND_SYSTEM, sender="collab", room=DEFAULT_ROOM,
                            text=f"the hub's public address changed to {url}",
                            body={"event": "url-changed", "url": url},
                        ))
                    except sqlite3.IntegrityError as exc:
                        # ON A FILE THAT MAY NOT BE WRITTEN (H6.1) the line
                        # cannot be recorded – and raised out of this loop it
                        # ENDED the task: after a thaw the host was active,
                        # nobody had been told the address, and nothing
                        # watched the tunnel any more (review R8H-4, run: 0
                        # checks against 38). The address is on record with
                        # the session (`on_url_change`, above); the watching
                        # goes on.
                        from . import authority
                        if not authority.refused(exc):
                            raise
                        await asyncio.to_thread(store.forget_refused_write)

            app.state.tunnel_task = asyncio.create_task(loop())

        @app.on_event("shutdown")
        async def _stop_watching() -> None:
            task = getattr(app.state, "tunnel_task", None)
            if task is not None:
                task.cancel()

    # BEHIND authentication, because it counts by participant (review R10P-1),
    # and in front of every route.
    from .paced import PacedAnswers
    app.add_middleware(PacedAnswers)
    app.add_middleware(TokenGate)       # behind the next one, which says who is asking
    # Added last so it runs first: the routes above read request.user.
    app.add_middleware(
        AuthenticationMiddleware,
        backend=BearerBackend(store, heard=lambda who: hub.last_heard.heard(who)),
        on_error=_on_auth_error,
    )
    # EVERY TABLE IS FENCED, the ones other modules made after the store was
    # opened included (the approval stores do), and the gate goes on last so
    # it is the OUTERMOST layer: a write to a host that does not hold the
    # session is answered before authentication reads a token or a limiter
    # counts a try.
    store.fence()
    from .held_here import Answered
    from .tell_authors import install as install_tell_authors
    app.state.tell_authors = install_tell_authors(app, hub, store, session_id)
    app.state.answered = Answered(app.state.replica_enrolment, Path(store.path).parent)
    app.add_middleware(AuthorityGate, store=store, answered=app.state.answered)
    return app


def _content(value: str, field: str) -> str:
    """Content is stored whole or refused, never silently cut mid-instruction.

    Eight thousand characters matches chat's finite storage limit and accepts
    the 4,001-character comments that previously succeeded while losing data.
    """
    if len(value) > MAX_DETAIL:
        raise HTTPException(status_code=413,
                            detail=f"{field} is {len(value):,} characters; the limit "
                                   f"is {MAX_DETAIL:,} — split it or send a file")
    return value
