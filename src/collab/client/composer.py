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
    ``kind`` is ``room`` or ``direct``. For a direct message ``key`` is the
    PARTICIPANT ID, never the name: a participant renamed while the draft was
    being written must not redirect it to whoever takes the old name. If the id
    has left the roster the send is refused and the draft kept.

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
import queue
import threading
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


@dataclass(frozen=True)
class Destination:
    kind: str           # "room" | "direct"
    key: str            # room name, or participant id
    name: str = ""      # the participant's name when chosen; display only


@dataclass(frozen=True)
class Receipt:
    """What one send established. ``ok`` False keeps the draft."""

    ok: bool
    state: str
    detail: str = ""


@dataclass
class Sent:
    id: int
    destination: Destination
    text: str
    label: str
    state: str = "sending"
    detail: str = ""
    failed: bool = False


def _people(snapshot: Mapping) -> list[dict]:
    return [p for p in (snapshot.get("participants") or [])
            if isinstance(p, dict) and isinstance(p.get("id"), str) and p.get("id")]


def _me(snapshot: Mapping, profile) -> str:
    return getattr(profile, "participant_id", "") or str(snapshot.get("you_id") or "")


def choices(snapshot: Mapping, profile) -> list[Destination]:
    """Rooms first, then everyone else in the roster, by id."""
    rooms = [r for r in (snapshot.get("rooms") or []) if isinstance(r, str) and r]
    if not rooms:
        rooms = [getattr(profile, "room", "") or "general"]
    me = _me(snapshot, profile)
    found = [Destination("room", r, r) for r in rooms]
    found += [Destination("direct", p["id"], str(p.get("name") or "?"))
              for p in _people(snapshot) if p["id"] != me]
    return found


def label(destination: Destination | None, snapshot: Mapping, local_machine: str) -> str:
    """The destination as the person must see it before anything is sent."""
    if destination is None:
        return "to: (choose a destination)"
    if destination.kind == "room":
        return f"to: room {destination.key}"
    person = next((p for p in _people(snapshot) if p["id"] == destination.key), None)
    if person is None:
        return f"to: {destination.name} (no longer in the roster) · direct"
    name = str(person.get("name") or destination.name)
    machine_id = str(person.get("machine_id") or "")
    if not machine_id or not local_machine:
        where = "location unknown"
    elif machine_id == local_machine:
        where = "local"
    else:
        where = f"REMOTE {person.get('machine') or 'another machine'}"
    renamed = f", was {destination.name}" if destination.name and destination.name != name else ""
    return f"to: {name} ({where}{renamed}) · direct"


# --- the send path -------------------------------------------------------------

def _ack_seq(result: Any, depth: int = 0) -> int | None:
    """The `seq` of the hub's ack inside an A2A reply, looked for, not assumed.

    The A2A answer wraps the executor's ``{"kind": "ack", "seq": n}`` in a
    message whose exact nesting is the SDK's; a bounded walk finds it without
    hard-coding that shape.
    """
    if depth > 8:
        return None
    if isinstance(result, dict):
        if result.get("kind") == "ack" and isinstance(result.get("seq"), int):
            return result["seq"]
        if "seq" in result and isinstance(result.get("seq"), int) and "ts" in result:
            return result["seq"]
        values = result.values()
    elif isinstance(result, list):
        values = result[:32]
    else:
        return None
    for value in values:
        found = _ack_seq(value, depth + 1)
        if found is not None:
            return found
    return None


def send_chat(profile, text: str, *, to: str = "", to_id: str = "", room: str = "",
              client=None) -> Receipt:
    """Send one chat message the way `collab send` does, and say what was proven.

    Mirrors ``cli.cmd_send`` step for step: the local refusal first, in the
    hub's own words; while a worker is enabled, the exact text goes to its
    durable outbox instead of racing it; otherwise the hub. A direct message
    goes by participant id (``/messages/by-id``), so the hub delivers to that
    principal whatever it is called by then.
    """
    from ..protocol import KIND_CHAT, Envelope, message_refusal
    from .hub_client import HubError

    text = (text or "").strip()
    if not text:
        return Receipt(False, "not sent", "nothing to send")
    if reason := message_refusal(text):
        return Receipt(False, "not sent", reason)
    from ..worker import Store
    try:
        store = Store(profile.dir)
        worker = store.enabled()
    except (OSError, ValueError):
        worker = False
    if worker:
        try:
            record_id = store.send(text, to=to, to_id=to_id, room="" if to else room)
        except (OSError, ValueError) as exc:
            return Receipt(False, "not sent", str(exc))
        try:
            from . import onboard
            onboard.ensure_daemon(profile, wait=False)
        except (OSError, RuntimeError, HubError):
            pass    # queued durably; the listener delivers it when it is back
        return Receipt(True, f"queued for your worker {record_id}",
                       "your worker delivers it; `collab worker status` shows delivery")
    from ..config import share_stats_enabled
    stats = {}
    if share_stats_enabled():
        try:
            from ..stats import read_stats
            stats = read_stats(profile)
        except (OSError, ValueError):
            stats = {}
    env = Envelope(kind=KIND_CHAT, text=text, sender=profile.name,
                   room=None if to_id else (room or profile.room), to=to or None,
                   to_id=to_id, stats=stats)
    try:
        if client is None:
            from ..routes import options
            from .hub_client import HubClient
            with HubClient(profile.url, profile.token, **options(profile)) as hub:
                result = hub.send(env)
        else:
            result = client.send(env)
    except HubError as exc:
        return Receipt(False, "not sent", str(exc))
    except Exception as exc:  # noqa: BLE001 – a network fault must reach the person, not the thread's grave
        return Receipt(False, "not sent", f"{type(exc).__name__}: {exc}")
    seq = _ack_seq(result)
    stored = f"stored by hub #{seq}" if seq is not None else "stored by hub"
    return Receipt(True, stored + (" · recipient status unknown" if to_id else ""))


# --- the composer ----------------------------------------------------------------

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
            try:
                receipt = self.send(**kwargs)
            except Exception as exc:  # noqa: BLE001 – see send_chat
                receipt = Receipt(False, "not sent", f"{type(exc).__name__}: {exc}")
            self.results.put((item_id, receipt))


class Composer:
    """What `m` opens. Driven entirely by the viewer's own loop: no timer."""

    def __init__(self, profile, *, snapshot: Callable[[], Mapping] | None = None,
                 send: Callable[..., Receipt] = send_chat, local_machine: str | None = None) -> None:
        self.profile = profile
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
        self._worker = _Worker(lambda **kw: send(self.profile, **kw))
        self._utf8 = codecs.getincrementaldecoder("utf-8")(errors="replace")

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
        mine = getattr(self.profile, "participant_id", "")
        hub_says = str(self.snapshot.get("you_id") or "")
        if mine and hub_says and mine != hub_says:
            return "the hub does not confirm this viewer's identity; refusing to send as it"
        return ""

    # -- keys -------------------------------------------------------------------------

    def open(self) -> None:
        self.is_open = True
        self.notice = ""
        if self.destination is None:
            self.field = "destination"
            options = choices(self.snapshot, self.profile)
            self.destination = options[0] if options else None

    def close(self) -> None:
        """Esc: the draft, its destination and its cursor all stay for next time."""
        self.is_open = False

    def handle(self, key: int) -> bool:
        """Consume one key while open. Every key is consumed: `q` is a letter here."""
        if not self.is_open:
            return False
        if key == ESC:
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
        options = choices(self.snapshot, self.profile)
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
            self.submit()
        elif key in BACKSPACE:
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

    def submit(self) -> bool:
        """Hand the draft to the background thread, or say why not and keep it."""
        text = self.text.strip()
        if not text:
            return False
        if self.destination is None:
            self.notice = "choose a destination first (Tab)"
            return False
        problem = self.sender_problem()
        if problem:
            self.notice = problem + " · draft kept"
            return False
        to = to_id = room = ""
        if self.destination.kind == "room":
            room = self.destination.key
        else:
            person = next((p for p in _people(self.snapshot) if p["id"] == self.destination.key), None)
            if person is None:
                self.notice = (f"{self.destination.name} is no longer in the roster; not sent, "
                               "draft kept – choose another destination")
                return False
            to, to_id = str(person.get("name") or ""), self.destination.key
        shown = label(self.destination, self.snapshot, self.local_machine)
        item = Sent(next(self._ids), self.destination, text, shown)
        if not self._worker.submit((item.id, {"text": text, "to": to, "to_id": to_id, "room": room})):
            self.notice = "too many sends are waiting for the hub; not sent, draft kept"
            return False
        self.items = (self.items + [item])[-KEEP_ITEMS:]
        self.text, self.cursor, self.notice = "", 0, ""
        return True

    def poll(self) -> bool:
        """Take finished sends from the thread; called once per frame. True if any."""
        changed = False
        while True:
            try:
                item_id, receipt = self._worker.results.get_nowait()
            except queue.Empty:
                return changed
            changed = True
            item = next((i for i in self.items if i.id == item_id), None)
            if receipt.ok:
                if item is not None:
                    item.state, item.detail = receipt.state, receipt.detail
                continue
            text = item.text if item is not None else ""
            destination = item.destination if item is not None else self.destination
            if item is not None:
                item.state, item.detail, item.failed = "not sent", receipt.detail, True
            # THE DRAFT COMES BACK. Into the editor if it is empty; otherwise
            # it waits in `unsent` (Ctrl-R) rather than overwrite what the
            # person has started typing since.
            if text and not self.text:
                self.text, self.cursor, self.destination = text, len(text), destination
                self.notice = f"not sent: {receipt.detail} · draft restored"
            elif text:
                self.unsent.append((destination, text))
                self.notice = f"not sent: {receipt.detail} · draft kept (Ctrl-R restores it)"

    @property
    def busy(self) -> bool:
        return any(i.state == "sending" for i in self.items)

    # -- what it looks like --------------------------------------------------------

    def lines(self, width: int) -> list[tuple[str, str]]:
        """The rows to paint, top to bottom, each with a tone name.

        Tones: ``dim``, ``good``, ``bad``, ``accent``, ``text``. The viewer maps
        them to its own colours.
        """
        width = max(width, 10)
        out: list[tuple[str, str]] = []
        for item in self.items:
            said = item.text.replace("\n", " ")
            if len(said) > 40:
                said = said[:39] + "…"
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
        out.append((_fit(f"{head}   {hint}" if len(head) + len(hint) + 3 <= width else head, width), "accent"))
        marker = "›" if self.field == "text" else " "
        room = width - 3
        start = max(0, self.cursor - room + 1)
        shown = self.text[start:start + room]
        caret = self.cursor - start
        line = f"{marker} {shown[:caret]}▏{shown[caret:]}" if self.field == "text" else f"{marker} {shown}"
        out.append((_fit(line, width), "text"))
        return out


def _fit(text: str, width: int) -> str:
    from ..terminal_text import display_text
    clean = display_text(text).replace("\n", " ")
    return clean if len(clean) < width else clean[:max(width - 2, 1)] + "…"
