"""The viewer's composer: say something, to someone named, and see only what is proven.

`m` in the viewer opens it. Two fields, always on screen together:

    from claude-1 · to: codex-1 (local) · direct          ↑↓ choose · Tab: text
    › can you rerun the failing test?▏

The destination is chosen in its own field from the roster, so a literal `@`
stays typable in the text and nothing is ever addressed by parsing what was
written. A draft cannot be sent without a destination.

Public surface
--------------

``Destination(kind, key, name)``
    ``kind`` is ``room``, ``direct`` or ``request`` (the fifth kind of the plan's
    table, D4.8: a work request to the team – ``key`` "" – or to the session's
    orchestrator – ``key`` its participant id). A request is not chat: it goes
    through ``client.intake.create``, the one path ``collab intake new`` takes,
    and is refined in private with whoever handles it. For a direct message ``key`` is the
    PARTICIPANT ID, never the name: a participant renamed while the draft was
    being written must not redirect it to whoever takes the old name. If the id
    has left the roster the send is refused and the draft kept.

    ``pane`` is no message at all: the words are typed into that agent's own
    pane on this machine, at once and whatever it shows (``pane_typing``, D4.3).
    ``key`` is its participant id. Offered on the dashboard alone, and only for
    panes that this machine has on record.

``label(destination, snapshot, local_machine) -> str``
    The composer line: ``to: room general``, ``to: codex-1 (local) · direct``,
    ``to: friday (REMOTE machine-3f2a91) · direct``.

``send_chat(profile, text, *, to="", to_id="", room="", client=None) -> Receipt``
    One message through the path ``collab send`` takes (``cli.cmd_send``): the
    same refusal check, the worker outbox when a worker is enabled, otherwise
    the hub – by participant id for a direct message.

``Composer(profile, snapshot=..., send=send_chat)``
    The state machine the viewer drives: ``open``, ``close``, ``handle(key)``,
    ``poll()``, ``lines(width)``. Sends run on ONE background thread fed by a
    bounded queue; the UI thread never waits for the network.

What the line under a sent message may say
-------------------------------------------

Only what something actually confirmed (plan section 3, «Evidence labels»):
``sending`` (handed to the background thread, nothing proven yet),
``queued for your worker <id>`` (the durable outbox wrote it), ``stored by hub
#<seq>`` (the hub committed it), then for a direct message ``recipient status
unknown``. Never «delivered» or «read»: nothing here observes either.
"""
from __future__ import annotations

import codecs
import curses
import itertools
import os
import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

#: Sends waiting for the background thread. A person types a message every
#: few seconds at most; eight outstanding means the hub is not answering, and
#: piling more behind it would only hide that. A full queue refuses the send
#: and keeps the draft.
QUEUE_SIZE = 8
#: Sent items kept on screen. The composer is a few lines tall; the history
#: of what was said is the conversation pane's job.
KEEP_ITEMS = 3
#: The longest draft accepted from the keyboard. The hub's own limit
#: (protocol.MAX_MESSAGE) is enforced at send with its own words; this only
#: stops a stuck key or a giant paste from growing the line without end.
MAX_DRAFT = 64 * 1024

ENTER = (10, 13, curses.KEY_ENTER)
BACKSPACE = (8, 127, curses.KEY_BACKSPACE)
ESC = 27
TAB = 9
CTRL_R = 18
#: Types a draft all the same that was refused because something else had the keys: that one, once (`pane_typing`).
CTRL_G = 7
#: Has a draft kept until the host is back that was refused because it is out of reach: that one, once (`kept`).
CTRL_K = 11


@dataclass(frozen=True)
class Destination:
    kind: str           # "room" | "direct" | "request" | "pane" | "protected" (shown, never chosen: `protected`)
    key: str            # room name, or participant id
    name: str = ""      # the participant's name when chosen; display only


@dataclass(frozen=True)
class Receipt:
    """What one send established. ``ok`` False keeps the draft."""

    ok: bool
    state: str
    detail: str = ""
    #: The request may have been stored: say so, and never call it «not sent».
    unknown: bool = False
    #: The host is out of reach and nothing left: Ctrl-K has it kept here until the host is back (`kept`).
    keepable: bool = False
    #: Not typed, because this would have read the words and not the agent; Ctrl-G has them typed to it all the same.
    anyway: str = ""


@dataclass
class Sent:
    id: int
    destination: Destination
    text: str
    label: str
    state: str = "sending"
    detail: str = ""
    failed: bool = False
    unknown: bool = False
    since: float = 0.0


def _people(snapshot: Mapping) -> list[dict]:
    return [p for p in (snapshot.get("participants") or [])
            if isinstance(p, dict) and isinstance(p.get("id"), str) and p.get("id")]


def _me(snapshot: Mapping, profile) -> str:
    return getattr(profile, "participant_id", "") or str(snapshot.get("you_id") or "")


def choices(snapshot: Mapping, profile) -> list[Destination]:
    """Rooms first, then everyone else in the roster, by id; then a work request to
    the session's orchestrator (single mode, when it is somebody else) and to the team."""
    rooms = [r for r in (snapshot.get("rooms") or []) if isinstance(r, str) and r]
    if not rooms:
        rooms = [getattr(profile, "room", "") or "general"]
    me = _me(snapshot, profile)
    found = [Destination("room", r, r) for r in rooms]
    found += [Destination("direct", p["id"], str(p.get("name") or "?"))
              for p in _people(snapshot) if p["id"] != me]
    lead = str(snapshot.get("orchestrator_id") or "")
    if snapshot.get("mode") == "single" and lead and lead != me:
        person = next((p for p in _people(snapshot) if p["id"] == lead), None)
        if person is not None:
            found.append(Destination("request", lead, str(person.get("name") or "?")))
    found.append(Destination("request", "", "team"))
    return found


def label(destination: Destination | None, snapshot: Mapping, local_machine: str) -> str:
    """The destination as the person must see it before anything is sent."""
    if destination is None:
        return "to: (choose a destination)"
    if destination.kind == "room":
        return f"to: room {destination.key}"
    if destination.kind == "pane":
        # BY WHAT IT DOES and not by where: beside «direct» it must not be taken for a message.
        return f"to: {destination.name or destination.key} · TYPED INTO ITS PANE on this machine, whatever it shows"
    if destination.kind == "request":
        if not destination.key:
            return "to: team · private request"
        person = next((p for p in _people(snapshot) if p["id"] == destination.key), None)
        name = str((person or {}).get("name") or destination.name)
        return f"to: orchestrator {name} · private request"
    person = next((p for p in _people(snapshot) if p["id"] == destination.key), None)
    if person is None:
        what = "protected request" if destination.kind == "protected" else "direct"
        return f"to: {destination.name or destination.key or '?'} (no longer in the roster) · {what}"
    name = str(person.get("name") or destination.name)
    machine_id = str(person.get("machine_id") or "")
    if not machine_id or not local_machine:
        where = "location unknown"
    elif machine_id == local_machine:
        where = "local"
    else:
        where = f"REMOTE {person.get('machine') or 'another machine'}"
    renamed = f", was {destination.name}" if destination.name and destination.name != name else ""
    what = "protected request" if destination.kind == "protected" else "direct"
    return f"to: {name} ({where}{renamed}) · {what}"


#: What is KNOWN of a protected request (`remote_requests.outcomes`), and the first thing after it
#: that is not. «delivered» is that record's word for «their adapter took it», which is not that
#: anybody read it (D4.3), and is not said here.
PROTECTED = {
    "offered": "awaiting their approval",
    "approved": "approved by them · not reported as submitted yet",
    "delivered": "submitted to their agent · read or begun: not reported",
    "answered": "answered",
    "declined": "declined",
    "failed": "failed, their agent did not get it",
    "uncertain": "it may or may not have reached their agent",
    "expired": "expired, no approval was reported",
    "reply-timeout": "approved · no answer in time",
}


def protected(rows: Any, snapshot: Mapping, local_machine: str) -> list[tuple[str, str]]:
    """A line for each protected request sent from here: to whom, which, and what is known of it.

    ONE SENT BY `collab remote offer`, the only way to send one: it needs the receiver's own
    session id, which no roster carries. Nothing is granted or sent from here, and it is not
    among the `choices`. The request's words are not in the record this is drawn from."""
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        state, until = str(row.get("state")), row.get("expires")
        said = PROTECTED.get(state, "its state is not known here")
        if state == "offered":
            if type(until) in (int, float) and 0 < until < 1e11:
                said += time.strftime(" · expires %H:%M", time.localtime(until))
            said += " · arrival not reported"
        # THE ID LAST: it is 35 characters, and in front of what is known it cut that off at 100 columns.
        said += f" · collab remote result {row['id']}" if state == "answered" else f" · {row['id']}"
        to = Destination("protected", str(row.get("to") or ""))
        tone = "bad" if state in ("failed", "uncertain") else "good" if state == "answered" else "dim"
        out.append((f"  {label(to, snapshot, local_machine)} → {said}", tone))
    return out


# --- the send path -------------------------------------------------------------

#: The hub's answer to a send is ``{"seq": n, "ts": "…"}`` – a few dozen bytes.
#: 64 KiB is a thousand times that; a hub writing more is broken or hostile
#: and is cut off before the viewer's memory pays for it.
MAX_RECEIPT = 64 * 1024
#: The whole exchange, even while bytes trickle in. A local hub answers in
#: milliseconds; fifteen seconds is what HubClient._bounded_request allows.
SEND_SECONDS = 15.0
#: The longest silence between two reads before the exchange is abandoned.
READ_SECONDS = 5.0
#: How long an item may say «sending» before the composer itself settles it
#: as «outcome unknown». The thread's own bounds end every exchange well
#: inside this; it is the backstop that keeps a stuck line from lying.
STUCK_SECONDS = SEND_SECONDS + READ_SECONDS + 5.0


class _Unknown(Exception):
    """The request may have reached the hub; whether it was stored is unproven."""


class _Refused(Exception):
    """The hub answered and did not store it, or the request never left."""

    #: The host is out of reach, and nothing else is wrong.
    away = False


def _out_of_reach(said: str) -> _Refused:
    refused = _Refused(said)
    refused.away = True
    return refused


def _post(client, path: str, body: dict) -> dict:
    """POST and read the answer under three bounds: size, total time, silence.

    The send path's own reader, rather than HubClient.send: that one buffers
    the whole response and has only httpx's per-read timeout, so a hub that
    floods would cost the viewer its memory and one that trickles would hold
    the send thread for ever.
    """
    import json
    import time
    import httpx
    from . import bounded_answer
    from .hub_client import HubError
    try:
        # The host compatibility check happens here, before any bearer or
        # message leaves; a failure in it is therefore «not sent».
        headers = client._headers({"Accept-Encoding": "identity"})
    except HubError as exc:
        from .kept import away, not_sent
        raise (_out_of_reach if away(exc) else _Refused)(not_sent(exc)) from exc
    deadline = time.monotonic() + SEND_SECONDS
    try:
        with bounded_answer.clocked(SEND_SECONDS, client._waited) as clock, client._client.stream(
                                   "POST", f"{client.base_url}{path}", json=body,
                                   headers=headers,
                                   timeout=httpx.Timeout(READ_SECONDS, connect=READ_SECONDS),
                                   follow_redirects=False) as response:
            data = bytearray()
            for chunk in response.iter_raw():
                if time.monotonic() > deadline:
                    raise _Unknown(f"the hub's answer took longer than {SEND_SECONDS:g} s")
                clock.body += len(chunk)
                if len(data) + len(chunk) > MAX_RECEIPT:
                    raise _Unknown(f"the hub's answer exceeded {MAX_RECEIPT // 1024} KiB")
                data.extend(chunk)
            status = response.status_code
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise _out_of_reach(f"cannot reach the hub: {exc}; nothing was sent") from exc
    except httpx.HTTPError as exc:
        raise _Unknown(f"the connection failed after the request was sent: {exc}") from exc
    except bounded_answer.Over as exc:
        raise _Unknown(f"the hub's answer {exc}") from exc
    try:
        parsed = json.loads(data) if data else {}
    except (ValueError, UnicodeError, RecursionError):
        parsed = {}
    if 400 <= status < 500:
        try:
            client.recheck_session()
        except HubError as exc:
            raise _Refused(f"{exc}; your session's hub did not receive it") from exc
    if status == 503:
        from .hub_client import NotAuthority, _refuse_without_authority
        try:
            _refuse_without_authority(status, parsed)
        except NotAuthority as exc:
            raise _Refused(f"{exc}; it was not stored") from exc
    if 400 <= status < 500:
        detail = parsed.get("detail") if isinstance(parsed, dict) else ""
        raise _Refused(f"the hub refused it ({status}): {str(detail or 'no reason given')[:300]}")
    if status >= 300 or not isinstance(parsed, dict):
        # A 5xx can follow a store that succeeded; an unreadable 2xx is a
        # store whose number we do not know. Neither is proof of «not sent».
        raise _Unknown(f"the hub answered {status} without a readable receipt")
    return parsed


def _keep(profile, text: str, to: str, to_id: str, room: str) -> Receipt:
    """What its person chose for this one message, after it was refused for want of a host (`collab send --when-back`)."""
    from . import kept, onboard
    from .operations import Backpressure
    try:
        op = kept.message(text, to=to, to_id=to_id, room=room or profile.room or "general")
        kept.keep(profile, op)
    except (kept.CannotKeep, Backpressure, OSError) as exc:
        return Receipt(False, "not kept", str(exc))
    try:
        onboard.ensure_daemon(profile, wait=False)
    except Exception:  # noqa: BLE001 – on disk; the listener sends it when it runs again
        pass
    until = time.strftime("%H:%M", time.localtime(kept.shown(op, time.time())["until"]))
    return Receipt(True, f"kept, NOT sent · waits here for the host until {until} · collab send --take-back {op['op_id']}")


def send_chat(profile, text: str, *, to: str = "", to_id: str = "", room: str = "",
              client=None, when_back: bool = False) -> Receipt:
    """Send one chat message the way `collab send` does, and say what was proven.

    Follows ``cli.cmd_send``: the local refusal first, in the hub's own words;
    while a worker is enabled, the exact text goes to its durable outbox
    instead of racing it; otherwise the hub.

    THREE DELIBERATE DIFFERENCES FROM ``cmd_send`` – do not «unify» them.
    ``collab send`` stays on standard A2A ``SendMessage`` by name: that surface
    is pinned by tests/test_the_a2a_client_surface_is_not_dead_code.py and is
    what the plan's A2A review (M9) judges, so moving it here is out of scope,
    and moving this onto it would lose what the composer needs:

    1. a direct message goes BY PARTICIPANT ID (``/messages/by-id``), so the
       hub delivers to that principal whatever it is called by then – a
       rename while the draft was open must not redirect it;
    2. it posts to the hub's ``/messages`` routes (the same fan-out as A2A
       SendMessage) through ``_post``, a reader bounded in size, total time
       and silence, because the viewer must not hang or balloon on a bad hub
       and because that answer carries the sequence number the receipt shows;
    3. with a worker enabled, «room or direct» is decided by ``to_id``, not by
       the name, so an id whose name is empty is never queued as a room message.

    A failure is told apart from an unknown outcome: a refusal or an
    unreachable hub is «not sent»; a connection lost after the request left
    is «outcome unknown», because the hub may have stored it and a resend
    would say it twice.
    """
    from ..protocol import EXT_PREFIX, message_refusal

    text = (text or "").strip()
    if not text:
        return Receipt(False, "not sent", "nothing to send")
    if reason := message_refusal(text):
        return Receipt(False, "not sent", reason)
    if when_back:
        return _keep(profile, text, to, to_id, room)
    from ..worker import Store
    try:
        store = Store(profile.dir)
        worker = store.enabled()
    except (OSError, ValueError):
        worker = False
    if worker:
        try:
            # Keyed on the id, not the name: an id whose name is empty would
            # otherwise be queued as a ROOM message.
            record_id = store.send(text, to=to, to_id=to_id, room="" if to_id else room)
        except (OSError, ValueError) as exc:
            return Receipt(False, "not sent", str(exc))
        try:
            from . import onboard
            onboard.ensure_daemon(profile, wait=False)
        except Exception:  # noqa: BLE001 – queued durably; the listener delivers it when it is back
            pass
        return Receipt(True, f"queued for your worker {record_id}",
                       "your worker delivers it; `collab worker status` shows delivery")
    from ..config import share_stats_enabled
    stats = {}
    if share_stats_enabled():
        try:
            from ..stats import read_stats
            stats = read_stats(profile) or {}
        except (OSError, ValueError):
            stats = {}
    body = {"kind": "chat", "text": text, "stats": stats}
    if to_id:
        path = f"{EXT_PREFIX}/messages/by-id"
        body.update(to=to or None, to_id=to_id)
    else:
        path = f"{EXT_PREFIX}/messages"
        body["room"] = room or profile.room
    try:
        if client is None:
            from ..routes import options
            from .hub_client import HubClient
            with HubClient(profile.url, profile.token, session=getattr(profile, "session_id", ""),
                           state_dir=getattr(profile, "dir", None), **options(profile)) as hub:
                answer = _post(hub, path, body)
        else:
            answer = _post(client, path, body)
    except _Refused as exc:
        return Receipt(False, "not sent", str(exc), keepable=exc.away)
    except _Unknown as exc:
        return Receipt(False, "outcome unknown", str(exc), unknown=True)
    except Exception as exc:  # noqa: BLE001 – whatever it was, the request may have left
        return Receipt(False, "outcome unknown", f"{type(exc).__name__}: {exc}", unknown=True)
    seq = answer.get("seq")
    stored = f"stored by hub #{seq}" if isinstance(seq, int) else "stored by hub"
    return Receipt(True, stored + (" · recipient status unknown" if to_id else ""))


# --- the composer ----------------------------------------------------------------

def send_request(profile, text: str, *, to_id: str = "") -> Receipt:
    """One work request through `client.intake.create` – the path `collab intake new`
    takes, never a second implementation. Its receipt names the request id: on an
    answer, «request in_… recorded»; on none, the id all the same, so the same text
    sent again is the SAME request (create keeps it by a digest of what was asked)."""
    from .intake import IntakeError, create
    try:
        done = create(profile, text, to=to_id)
    except IntakeError as exc:
        said = str(exc)
        # REFUSED HERE is not «unknown» (A4): `not sent: …` is the schema's
        # refusal before anything left this machine – a request over its 4,000
        # characters, a bad target – and says so; only a request that may have
        # reached the hub is «outcome unknown».
        if said.startswith("not sent"):
            return Receipt(False, "not sent", said)
        found = next((w for w in said.replace(";", " ").split() if w.startswith("in_")), "")
        prefix = f"request {found} – " if found and said.count(found) == 0 else ""
        return Receipt(False, "not answered", prefix + said, unknown=True)
    handler = "unclaimed" if not to_id else "waiting for its handler"
    return Receipt(True, f"request {done['id']} recorded (revision {done['revision']}) · {handler}")


class _Worker:
    """One daemon thread draining a bounded queue of sends.

    The thread lives only while there is something to send: it exits the
    moment the queue is empty, so an open viewer that is not sending holds no
    thread at all. The lock closes the race in which a job arrives just as the
    thread decides to leave: either it takes the job, or the submitter sees no
    thread and starts one.
    """

    def __init__(self, send: Callable[..., Receipt]) -> None:
        self.send = send
        self.jobs: queue.Queue = queue.Queue(maxsize=QUEUE_SIZE)
        self.results: queue.Queue = queue.Queue()
        self.thread: threading.Thread | None = None
        self._lock = threading.Lock()
        #: When the thread TOOK each job. A job waiting behind a slow one has
        #: not started its exchange; timing it from submit would settle it as
        #: «unknown» and give its draft back while it is still going to be sent.
        self.started: dict[int, float] = {}

    def submit(self, job) -> bool:
        with self._lock:
            try:
                self.jobs.put_nowait(job)
            except queue.Full:
                return False
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name="collab-composer-send", daemon=True)
                self.thread.start()
        return True

    def _run(self) -> None:
        while True:
            with self._lock:
                try:
                    item_id, kwargs = self.jobs.get_nowait()
                except queue.Empty:
                    self.thread = None
                    return
                self.started[item_id] = time.monotonic()
            try:
                receipt = self.send(**kwargs)
            except Exception as exc:  # noqa: BLE001 – see send_chat
                receipt = Receipt(False, "not sent", f"{type(exc).__name__}: {exc}")
            self.started.pop(item_id, None)
            self.results.put((item_id, receipt))


class Composer:
    """What `m` opens. Driven entirely by the viewer's own loop: no timer."""

    def __init__(self, profile, *, snapshot: Callable[[], Mapping] | None = None,
                 send: Callable[..., Receipt] = send_chat, local_machine: str | None = None,
                 request: Callable[..., Receipt] = send_request,
                 offered: Callable[[], Any] | None = None,
                 panes: Callable[[], Any] | None = None) -> None:
        self.profile = profile
        #: The panes of agents here, as the dashboard last read them (`pane_typing.known`); none in another view.
        self._panes = panes or (lambda: ())
        #: The protected requests sent from here, as the dashboard last read them.
        self._offered = offered or (lambda: [])
        self._snapshot = snapshot or (lambda: {})
        self._local_machine = local_machine
        self.is_open = False
        self.field = "destination"
        self.destination: Destination | None = None
        self.text = ""
        self.cursor = 0
        self.notice = ""
        self.items: list[Sent] = []
        self.unsent: list[tuple[Destination, str]] = []
        self._ids = itertools.count(1)
        # ONE queue for both kinds, so a request and a message keep the order
        # they were written in; a job naming `request` goes to client.intake.
        def job(**kw: Any) -> Receipt:
            if "pane" in kw:
                from .pane_typing import type_words
                return type_words(self.profile, kw["pane"], kw["text"], anyway=kw["anyway"])
            if kw.pop("request", False):
                return request(self.profile, **kw)
            return send(self.profile, **kw)
        self._worker = _Worker(job)
        # WORDS FOR A PANE HAVE A THREAD OF THEIR OWN: behind a message to a hub that did not answer they were typed twenty
        # seconds late, into whatever the pane showed by then.
        self._typist = _Worker(job)
        #: The draft that Ctrl-G would type all the same, where, and what would read it. For THAT send alone.
        self._refused: tuple[Destination, str, str] | None = None
        #: The draft that Ctrl-K would have kept until the host is back, and to whom. For THAT one alone.
        self._keepable: tuple[Destination, str] | None = None
        self._utf8 = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._enter = False

    # -- what is around it --------------------------------------------------------

    @property
    def snapshot(self) -> Mapping:
        value = self._snapshot()
        return value if isinstance(value, Mapping) else {}

    @property
    def local_machine(self) -> str:
        if self._local_machine is None:
            try:
                from ..peers import machine_id
                self._local_machine = machine_id()
            except (OSError, ValueError):
                self._local_machine = ""
        return self._local_machine

    def sender_problem(self) -> str:
        """Why this viewer may not speak, or "".

        The viewer speaks as its profile. The hub's own snapshot says who it
        thinks this viewer is (``you_id``); a profile whose participant id the
        hub does not confirm would put words in somebody else's mouth.
        """
        if not getattr(self.profile, "token", ""):
            return "this viewer has no participant credentials, so it cannot send"
        stranger = _stranger()
        if stranger:
            return stranger
        mine = getattr(self.profile, "participant_id", "")
        hub_says = str(self.snapshot.get("you_id") or "")
        if mine and hub_says and mine != hub_says:
            return "the hub does not confirm this viewer's identity; refusing to send as it"
        return ""

    # -- keys -------------------------------------------------------------------------

    def _choices(self) -> list[Destination]:
        panes = [Destination("pane", p.participant_id, p.name) for p in self._panes()]
        return choices(self.snapshot, self.profile) + sorted(panes, key=lambda d: d.name)

    def open(self) -> None:
        self.is_open = True
        self.notice = ""
        if self.destination is None:
            self.field = "destination"
            options = self._choices()
            self.destination = options[0] if options else None

    def close(self) -> None:
        """Esc: the draft, its destination and its cursor all stay for next time. Not the leave to type it all the same."""
        self.is_open = False
        self._refused = self._keepable = None

    def finish(self) -> None:
        """The viewer closes: words that are being typed get their Enter, which comes a moment after them."""
        if (thread := self._typist.thread) is not None:
            thread.join(2.0)

    def handle(self, key: int) -> bool:
        """Consume one key while open. Every key is consumed: `q` is a letter here."""
        if not self.is_open:
            return False
        if key == ESC:
            self._enter = False
            self.close()
            return True
        if key in (TAB, curses.KEY_BTAB):
            self.field = "text" if self.field == "destination" else "destination"
            return True
        if self.field == "destination":
            self._destination_key(key)
        else:
            self._text_key(key)
        return True

    def _destination_key(self, key: int) -> None:
        options = self._choices()
        if key in (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_LEFT, curses.KEY_RIGHT) and options:
            step = -1 if key in (curses.KEY_UP, curses.KEY_LEFT) else 1
            at = next((i for i, d in enumerate(options) if d.kind == getattr(self.destination, "kind", None)
                       and d.key == getattr(self.destination, "key", None)), -1)
            self.destination = options[(at + step) % len(options)]
        elif key in ENTER:
            self.field = "text"
        elif 32 < key < 127:
            # A letter jumps to the next destination whose name starts with it:
            # quick to reach anyone without a filter box to explain.
            letter = chr(key).lower()
            start = next((i for i, d in enumerate(options) if d == self.destination), -1)
            ordered = options[start + 1:] + options[:start + 1]
            hit = next((d for d in ordered if d.name.lower().startswith(letter)
                        or d.key.lower().startswith(letter)), None)
            if hit is not None:
                self.destination = hit

    def _text_key(self, key: int) -> None:
        if key in ENTER:
            # NOT SENT YET. A paste arrives as one burst of keys, its newlines
            # as Enters; sending on each would turn one pasted paragraph into
            # several messages. The Enter waits for the end of the burst: if
            # more text follows in the same burst it was a line break, and
            # poll() – the next frame – sends whatever is still pending.
            self._enter = True
            return
        if self._enter and key not in BACKSPACE:
            self._enter = False
            if 32 <= key < 256 and len(self.text) < MAX_DRAFT:
                self.text = self.text[:self.cursor] + "\n" + self.text[self.cursor:]
                self.cursor += 1
        if key in BACKSPACE:
            if self.cursor:
                self.text = self.text[:self.cursor - 1] + self.text[self.cursor:]
                self.cursor -= 1
        elif key == curses.KEY_LEFT:
            self.cursor = max(self.cursor - 1, 0)
        elif key == curses.KEY_RIGHT:
            self.cursor = min(self.cursor + 1, len(self.text))
        elif key in (curses.KEY_HOME, 1):
            self.cursor = 0
        elif key in (curses.KEY_END, 5):
            self.cursor = len(self.text)
        elif key == CTRL_G:
            refused, self._refused = self._refused, None
            if refused is not None and refused[:2] == (self.destination, self.text.strip()):
                self.submit(anyway=refused[2])
        elif key == CTRL_K:
            keepable, self._keepable = self._keepable, None
            if keepable == (self.destination, self.text.strip()):
                self.submit(when_back=True)
        elif key == CTRL_R and self.unsent and not self.text:
            self.destination, self.text = self.unsent.pop(0)
            self.cursor = len(self.text)
            self.notice = "unsent draft restored"
        elif 32 <= key < 127 or 128 <= key < 256:
            # getch hands over UTF-8 one byte at a time; the incremental
            # decoder holds a partial character until it is whole.
            piece = chr(key) if key < 128 else self._utf8.decode(bytes([key]))
            if piece and len(self.text) + len(piece) <= MAX_DRAFT:
                self.text = self.text[:self.cursor] + piece + self.text[self.cursor:]
                self.cursor += len(piece)

    # -- sending ----------------------------------------------------------------------

    def submit(self, *, anyway: str = "", when_back: bool = False) -> bool:
        """Hand the draft to the background thread, or say why not and keep it."""
        self._refused = self._keepable = None
        text = self.text.strip()
        if not text:
            return False
        if self.destination is None:
            self.notice = "choose a destination first (Tab)"
            return False
        # TYPING SPEAKS TO NOBODY IN THE SESSION, as nobody: no credential is asked for.
        problem = self.sender_problem() if self.destination.kind != "pane" else ""
        if problem:
            self.notice = problem + " · draft kept"
            return False
        to = to_id = room = ""
        job: dict[str, Any]
        if self.destination.kind == "request":
            job = {"request": True, "text": text, "to_id": self.destination.key}
        elif self.destination.kind == "pane":
            job = {"pane": self.destination.key, "text": text, "anyway": anyway}
        elif self.destination.kind == "room":
            room = self.destination.key
        else:
            person = next((p for p in _people(self.snapshot) if p["id"] == self.destination.key), None)
            if person is None:
                self.notice = (f"{self.destination.name} is no longer in the roster; not sent, "
                               "draft kept – choose another destination")
                return False
            to, to_id = str(person.get("name") or ""), self.destination.key
        if self.destination.kind not in ("request", "pane"):
            job = {"text": text, "to": to, "to_id": to_id, "room": room, **({"when_back": True} if when_back else {})}
        shown = label(self.destination, self.snapshot, self.local_machine)
        item = Sent(next(self._ids), self.destination, text, shown, since=time.monotonic())
        if not (self._typist if self.destination.kind == "pane" else self._worker).submit((item.id, job)):
            self.notice = "too many sends are waiting for the hub; not sent, draft kept"
            return False
        self.items.append(item)
        # Settled lines scroll away; an item still sending never does, or
        # its draft could not be given back if it fails.
        settled = [i for i in self.items if i.state != "sending"]
        drop = {id(i) for i in settled[:max(len(settled) - KEEP_ITEMS, 0)]}
        self.items = [i for i in self.items if id(i) not in drop]
        self.text, self.cursor, self.notice = "", 0, ""
        return True

    def poll(self) -> bool:
        """Once per frame: send a pending Enter, collect answers, settle stuck sends."""
        changed = False
        if self._enter:
            self._enter = False
            self.submit()
            changed = True
        while True:
            try:
                item_id, receipt = (self._worker if self._typist.results.empty() else self._typist).results.get_nowait()
            except queue.Empty:
                break
            changed = True
            item = next((i for i in self.items if i.id == item_id), None)
            if item is None:
                continue
            if receipt.ok:
                late = item.unknown
                item.state, item.detail, item.failed, item.unknown = receipt.state, receipt.detail, False, False
                if late:
                    self.notice = (f"the message settled as unknown was {receipt.state} after all; "
                                   "do not resend it")
                continue
            # THE KEY STANDS FIRST. A notice is cut at its END in a narrow terminal, and the one thing a person can do
            # about a refusal that may be overruled was the last thing it said: there it was the first to go.
            # `anyway` begins with the name of whatever would read the words (`pane_typing._look`).
            key = f"Ctrl-G types it into {receipt.anyway.split(':')[0]} all the same, this once · " if receipt.anyway else ""
            if receipt.keepable:
                key = "Ctrl-K keeps it here until the host is back, an hour at most · "
            took = self._give_back(item, receipt.state, key + receipt.detail, unknown=receipt.unknown)
            if not took and item.unknown and not receipt.unknown:
                # SETTLED AS «UNKNOWN» AND REFUSED AFTER ALL: that it did not go is news. The draft is back since then, and
                # neither key that would act on a refusal is armed for it: what stands in the line may be another by now.
                item.state, item.detail, item.unknown = receipt.state, receipt.detail, False
                self.notice = f"the message settled as unknown was {receipt.state} after all: {receipt.detail} · it can be sent again"
            if took and receipt.keepable and (self.destination, self.text) == (item.destination, item.text):
                self._keepable = (item.destination, item.text)
            if took and receipt.anyway and (self.destination, self.text) == (item.destination, item.text):
                self._refused = (item.destination, item.text, receipt.anyway)
        now = time.monotonic()
        for item in self.items:
            began = self._worker.started.get(item.id) or self._typist.started.get(item.id)
            # Only a job whose exchange has begun can be stuck. One still in
            # the queue will be sent; giving its draft back now would invite
            # the person to send it a second time.
            if item.state == "sending" and began is not None and now - began > STUCK_SECONDS:
                self._give_back(item, "outcome unknown", f"no answer in {STUCK_SECONDS:g} s", unknown=True)
                changed = True
        return changed

    def _give_back(self, item: Sent, state: str, detail: str, *, unknown: bool) -> bool:
        """Mark a send as not proven, and return its draft without losing a newer one. False: it was settled before."""
        if item.state != "sending":
            return False    # already settled (a late failure after the backstop)
        item.state, item.detail, item.failed, item.unknown = state, detail, True, unknown
        what = ("perhaps typed" if unknown else "not typed") if item.destination.kind == "pane" else (
            "outcome unknown – check the conversation before resending" if unknown else "not sent")
        # THE DRAFT COMES BACK. Into the editor if it is empty; otherwise it
        # waits in `unsent` (Ctrl-R) rather than overwrite what the person has
        # started typing since.
        if not self.text:
            self.text, self.cursor, self.destination = item.text, len(item.text), item.destination
            self.notice = f"{what}: {detail} · draft restored"
        else:
            self.unsent.append((item.destination, item.text))
            self.notice = f"{what}: {detail} · draft kept (Ctrl-R restores it)"
        return True

    @property
    def busy(self) -> bool:
        return any(i.state == "sending" for i in self.items)

    # -- what it looks like --------------------------------------------------------

    def lines(self, width: int) -> list[tuple[str, str]]:
        """The rows to paint, top to bottom, each with a tone name.

        Tones: ``dim``, ``good``, ``bad``, ``accent``, ``text``; the viewer maps
        them to its colours. Closed, only what still needs the person's eyes
        is returned – a send in flight, one that failed or whose outcome is
        unknown, and the notice – so a failure after Esc is not invisible.
        """
        width = max(width, 10)
        items = self.items if self.is_open else [i for i in self.items if i.state == "sending" or i.failed]
        out: list[tuple[str, str]] = []
        if self.is_open:
            out += [(_fit(text, width), tone) for text, tone in
                    protected(self._offered(), self.snapshot, self.local_machine)]
        for item in items:
            said = _clip(item.text.replace("\n", " ⏎ "), 40)
            state = item.state + (f": {item.detail}" if item.failed and item.detail else "")
            tone = "bad" if item.failed else "dim" if item.state == "sending" else "good"
            out.append((_fit(f"  {item.label} «{said}» → {state}", width), tone))
        if self.notice:
            out.append((_fit("  " + self.notice, width), "bad"))
        if not self.is_open:
            return out
        snapshot = self.snapshot
        sender = getattr(self.profile, "name", "?")
        marker = "▸" if self.field == "destination" else " "
        hint = "↑↓/letter: choose · Tab: text · Esc: keep draft" if self.field == "destination" \
            else "Enter: send · Tab: destination · Esc: keep draft"
        head = f"{marker}from {sender} · {label(self.destination, snapshot, self.local_machine)}"
        if _width(head) + _width(hint) + 3 < width:
            head = f"{head}   {hint}"
        out.append((_fit(head, width), "accent"))
        out.append((_fit(self._edit_line(width), width), "text"))
        return out

    def _edit_line(self, width: int) -> str:
        """The draft, windowed by COLUMNS so the caret stays on screen.

        Measured in display columns, not characters: one CJK character is two
        columns, and a character-count window ran the line off the pane.
        """
        shown = self.text.replace("\n", "⏎")
        if self.field != "text":
            return "  " + _clip(shown, width - 3)
        room = max(width - 4, 4)
        before, after = shown[:self.cursor], shown[self.cursor:]
        while before and _width(before) > room - 1:
            before = before[1:]
        after = _clip(after, max(room - _width(before), 0))
        return f"› {before}▏{after}"


def _width(text: str) -> int:
    from ..columns import width
    return width(text)


def _clip(text: str, limit: int) -> str:
    from ..columns import clip
    return clip(text, max(limit, 0))


def _stranger() -> str:
    """The guard `collab send` applies (cli._acting_as_a_stranger), asked here.

    `collab watch` opens with the laxer profile lookup, which falls back to
    the repository's default state directory. With two live agents in one
    repository that can be the OTHER agent's directory, and a composer there
    would put words in a colleague's mouth. Same conditions, same refusal.
    """
    from ..config import HomeSelectionError, bound_home, claimed_home, held_homes
    try:
        if os.environ.get("COLLAB_HOME") or bound_home() is not None or claimed_home() is not None:
            return ""
        if len(held_homes()) >= 2:
            return ("two or more agents hold collab state here and nothing proves which one this "
                    "viewer is; reopen it with COLLAB_HOME set")
    except (OSError, ValueError, HomeSelectionError):       # the last: a process above did not say in time what it is
        return "cannot establish which agent this viewer speaks for"
    return ""


def _fit(text: str, width: int) -> str:
    """One row: control characters neutralised, cut to the pane in COLUMNS."""
    from ..terminal_text import display_line
    return _clip(display_line(text), width - 1)
