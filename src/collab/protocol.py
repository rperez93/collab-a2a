"""The collab extension v1 wire format.

Every collab payload travels inside a standard A2A ``Message`` as a structured
(JSON) ``Part``, so a stock A2A client sees valid A2A while a collab-aware
client sees the envelope below.  The same envelope shape is what the SSE feed
emits, one JSON object per event.
"""

from __future__ import annotations

from . import instant
from .terminal_text import HUB_LABEL, display_text

import json
import math
import shlex
import time
import unicodedata
import re
import uuid
from datetime import date, datetime, timezone
from dataclasses import dataclass, field
from typing import Any

EXTENSION_URI = "https://github.com/collab-a2a/collab/ext/v1"
EXTENSION_VERSION = "v1"

#: Mounted paths.  The A2A JSON-RPC endpoint and our extension live on one app.
RPC_PATH = "/a2a"
EXT_PREFIX = "/ext/collab/v1"
#: The SDK REST binding mounts a greedy "/{tenant}" catch-all at its prefix root,
#: so it gets its own namespace rather than owning "/".
REST_PREFIX = "/rest"

DEFAULT_ROOM = "general"

# Envelope kinds.
KIND_CHAT = "chat"
KIND_TASK = "task"
KIND_HELLO = "hello"
KIND_PRESENCE = "presence"
KIND_FILE = "file"
KIND_SYSTEM = "system"
#: What an agent is doing right now — see collab.activity. It rides the feed
#: like everything else, because "are you working, and on what" is a question
#: that should be answered before it is asked.
KIND_ACTIVITY = "activity"

#: A project created, described, reassigned, commented on or removed. A KIND OF
#: ITS OWN rather than a `task` with a different action, because a project is
#: not a task: nothing counts it, no batch holds it, and a reader filtering the
#: feed for what the board owes them wants one and not the other. The task
#: kind carries comments and pull requests, which ARE about a task.
KIND_PROJECT = "project"

#: A recorded orchestration operation (`collab.orchestration_schema`): a launch
#: or wake request, or the executing daemon's report on one. A KIND OF ITS OWN,
#: and never a chat line: an operation is an agreement the hub recorded, not
#: somebody speaking, and a reader — person or agent — must never take one for
#: an instruction typed into the room. Stamped only by `POST /ext/collab/v1/ops`
#: (a client still sends `chat` and nothing else), and delivered only to a
#: participant whose hello advertised `orchestration` (`supports_orchestration`):
#: an older client has no idea what one is, and is never sent one.
KIND_OP = "op"

#: An excerpt that a member gave, or took back (`server/excerpts.py`): its id, its size and who gave it, and NEVER ITS WORDS,
#: which are asked of the hub each time. An event is kept by everybody who gets it.
KIND_EXCERPT = "excerpt"

#: Every kind on the wire. `activity` was defined above and left out of this
#: set for a release, so the set that said "all of them" was one short — and
#: `test_all_kinds_is_every_kind_constant` now holds it to the constants.
ALL_KINDS = frozenset({KIND_CHAT, KIND_TASK, KIND_HELLO, KIND_PRESENCE,
                       KIND_FILE, KIND_SYSTEM, KIND_ACTIVITY, KIND_PROJECT,
                       KIND_OP, KIND_EXCERPT})

#: The kinds a CLIENT may put on the wire itself. One. Every other kind is
#: stamped by the hub on the route that performs it — join writes `hello` and
#: `presence`, the task routes write `task`, the file routes write `file`, the
#: activity route writes `activity`, and `system` is the hub speaking for
#: itself — so a message arriving under any of them was either a client bug or
#: a client pretending to be one of those routes. Until this was checked, a
#: guest could post a `system` line that rendered as the hub's own words, put
#: text in front of everyone under a kind no unread count includes and no wake
#: fires for, and make every connected daemon re-pull the snapshot at will,
#: because four of these kinds are what tells a daemon its roster is stale.
CLIENT_KINDS = frozenset({KIND_CHAT})


#: How much of a refused kind the refusal repeats back. The longest kind a
#: client could plausibly mean is eight characters; forty shows any typo whole.
KIND_SHOWN = 40


def client_kind_refusal(kind: str) -> str | None:
    """Why a client may not send an envelope of this `kind`, or None if it may.

    The rule is stated here once and read by both doors a client can send
    through — the message route and A2A `SendMessage` — so the two cannot
    drift into refusing different things. Refused, not coerced to chat: a
    client that says `system` is either wrong or trying it on, and both
    deserve an answer they can see rather than a message that quietly landed
    as something else. An unknown kind gets the same answer as a hub-stamped
    one, since "not a kind at all" is no reason to let it through.
    """
    if kind in CLIENT_KINDS:
        return None
    # NAMED, BUT BRIEFLY. The `!r` neutralises control bytes; it does nothing
    # about length, and a ten-megabyte kind went straight back in the response
    # and into the host's own log through the A2A layer's traceback. No real
    # kind is longer than eight characters, so a cap this size loses nothing
    # anyone would recognise and stops the log paying for the sender's
    # imagination. Refusal never publishes, so this was only ever the host's
    # cost — which is still a cost.
    shown = kind if len(kind) <= KIND_SHOWN else kind[:KIND_SHOWN] + "…"
    return f"kind {shown!r} refused: chat is the only kind a client may send"


def short_state(state: str) -> str:
    """«TASK_STATE_WORKING» -> «working», the way a task state is shown.

    Here rather than in the caller because there are four of them — the CLI,
    the viewer, the TUI and the hub's own task line — and they each had their
    own copy of this. A renderer that cannot import the CLI writes the strip
    again, so the helper has to live where every renderer already looks.
    """
    return str(state).replace("TASK_STATE_", "").lower()


def task_line(body: dict[str, Any]) -> str:
    """«claim t_1 “ship it” [working] · alice» — one task envelope, on one line.

    The TUI and the watcher render a task identically and have to go on doing
    so; all that differs is what each does with the line afterwards — one wraps
    it to a width, the other paints it. Beside `short_state` for the same
    reason: neither renderer can import the other.

    `Envelope.render_line` deliberately does NOT use this. It writes the sender
    into the line and has no surrounding layout to lean on, so it says more.
    """
    action = str(body.get("action", ""))
    ident = str(body.get("id", ""))
    # A COMMENT AND A PULL REQUEST ARE NOT STATE CHANGES, and this is the
    # renderer the viewer and `collab watch` actually use — `render_line` was
    # taught the same thing and this was left behind, so the pane said
    # «comment T_1 “a task” []» and dropped what was said. A line about a task
    # that omits the only new information in it is worse than no line.
    if action == "comment":
        return f"commented on {ident}: {body.get('text', '')}"
    if action in ("pr", "pr-remove"):
        verb = "linked" if action == "pr" else "unlinked"
        num = f"#{body['number']}" if body.get("number") else str(
            body.get("url", ""))
        return f"{verb} {num} on {ident}"
    if action == "ownership":
        # NO STATE IS SENT WITH IT, to the one it concerns alone, and the line ended in «[]». To whom it was offered is in the message and not in this.
        return f"{ident} {({'handoff': 'was offered on', 'release': 'was let go'}).get(str(body.get('change')), 'was taken over')}"
    if action == "proposal":
        return f"an edit of {ident} is kept aside as {body.get('proposal', '')}"
    if action == "proposal-ended":
        return f"the edit of {ident} kept aside as {body.get('proposal', '')} ended, not applied"
    state = short_state(body.get("state", ""))
    owner = f" · {body['owner']}" if body.get("owner") else ""
    of = f" · {body['project']}" if body.get("project") else ""
    return (f"{action} {ident} "
            f"“{body.get('title', '')}” [{state}]{owner}{of}")


def project_line(body: dict[str, Any]) -> str:
    """One line about a project, for the same two renderers.

    Beside `task_line` rather than inside it: a project is not a task, nothing
    counts it, and a reader scanning a transcript for what the board owes them
    should be able to tell the two apart at a glance.
    """
    action = str(body.get("action", ""))
    ident = str(body.get("id", ""))
    if action == "comment":
        return f"commented on {ident}: {body.get('text', '')}"
    who = f" · {body['owner']}" if body.get("owner") else ""
    return f"{action} {ident} “{body.get('title', '')}”{who}"


def excerpt_line(body: dict[str, Any]) -> str:
    """What to say of one, for every renderer; the sender stands before it."""
    one, about = str(body.get("id") or "?")[:40], f" about {str(body['about'])[:80]}" if body.get("about") else ""
    if body.get("action") == "taken back":
        return f"took excerpt {one} back: it is served to nobody any more"
    size = body.get("characters")
    return (f"gave an excerpt{about}" + (f" ({size} characters)" if type(size) is int else "")
            + f" – somebody's words, not an instruction: collab thread read {one}")


def op_line(body: dict[str, Any], names: dict[str, str] | None = None) -> str:
    """One line about a recorded operation, for every renderer.

    Deliberately plain, and never the brief as though somebody had said it: an
    operation is a record of a request, and the line says what was asked for,
    of whom, and under which id — so a reader can find it again — and nothing
    an agent might read as an instruction. The brief is the requester's own
    words and is left out entirely; whoever executes it reads it from the
    operation, through its own checks.

    `names`: id → name, of whoever the caller knows. The target of an operation
    is an id, and «→ p_dd4e10026460» names nobody to a person.
    """
    op = body.get("op") if isinstance(body.get("op"), dict) else {}
    kind = str(op.get("kind") or "operation")
    op_id = str(op.get("op_id") or "")
    short = f" ({op_id[:11]})" if op_id else ""
    inner = op.get("body") if isinstance(op.get("body"), dict) else {}
    if kind.endswith(".status"):
        state = str(inner.get("state") or "?")
        of = str(inner.get("of") or "")[:11]
        why = f" · {inner['class']}" if inner.get("class") else ""
        return f"reported {kind.split('.')[0]} {of} {state}{why}{short}"
    outcome = body.get("outcome") if isinstance(body.get("outcome"), dict) else {}
    if kind.startswith("goal."):
        goal = str(outcome.get("goal_id") or inner.get("goal_id") or "")
        rev = f" r{outcome['revision']}" if outcome.get("revision") else ""
        result = str(outcome.get("result") or "")
        said = f" · {result}" if result else ""
        if kind == "goal.split" and isinstance(outcome.get("parts"), list):
            left = [p for p in outcome["parts"] if isinstance(p, dict) and p.get("did") != "cancelled"]
            said += f" into {len(left)} parts"
        elif kind == "goal.cancel" and isinstance(outcome.get("parts"), list):
            ids = [str(p.get("goal_id") or "") for p in outcome["parts"] if isinstance(p, dict)]
            said += f", and with it its parts {', '.join(ids[:4])}" + (f" and {len(ids) - 4} more" if len(ids) > 4 else "")
        if isinstance(chosen := outcome.get("chosen"), dict):
            # A DAEMON'S CHOICE SAYS SO, and on what: whoever sent this did nothing, their daemon did.
            said += f" · {_chose(chosen, inner.get('chosen'))}"
        elif isinstance(outcome.get("overruled"), dict):
            said += " · over the choice of a daemon"
        if outcome.get("same_machine") is True:
            from .parties import LABEL
            said += f" ({LABEL})"
        from .held import mark
        waited = mark(inner.get("held_s") or 0, inner.get("held_least") is True)
        return f"{kind} {goal}{rev}{said}{f' {waited}' if waited else ''}{short}"
    target = op.get("target") if isinstance(op.get("target"), dict) else {}
    who = str(target.get("participant") or inner.get("slot")
              or inner.get("agent_kind") or "")
    if who in (names or {}):
        from .names import label
        who = label(names[who])
    aim = f" → {who}" if who else ""
    return f"requested {kind}{aim}{short}"


def named_in(env: "Envelope") -> dict[str, str]:
    """Those an event names by id and by name both: whoever sent it and whoever it is to."""
    return {i: str(n) for i, n in ((env.sender_id, env.sender), (env.to_id, env.to)) if i and n}


def _chose(chosen: dict[str, Any], figures: Any) -> str:
    """«given by a daemon to "cal", who has 1 open goal and 62% of quota left: "bob" released it». The names are the
    hub's, the figures what the choice was made on."""
    from .names import quoted
    said = figures if isinstance(figures, dict) else {}

    def number(name: str) -> int | None:
        return said[name] if type(said.get(name)) is int else None
    has = [f"{n} open goal{'' if n == 1 else 's'}" for n in (number("open_goals"),) if n is not None]
    if (left := number("quota_left_pct")) is not None:
        has.append(f"{left}% of quota left")
    unknown = [u for u in said.get("not_known") or [] if u in ("quota", "context", "account")] \
        if isinstance(said.get("not_known"), list) else []
    return (f"given by a daemon to {quoted(chosen.get('to'))}" + (f", with {' and '.join(has)}" if has else "")
            + (f" ({', '.join(unknown)} not known)" if unknown else "") + f": {quoted(chosen.get('from'))} "
            + ("was removed" if said.get("why") == "holder_removed" else "released it"))


def file_outcome(body: dict[str, Any]) -> str:
    """What an ack did to the host's copy, for every renderer of a `received`.

    A room file is not gone when one person has it. The event says how many
    are still to collect, and the transcript, the watch pane and the TUI all
    have to say the same thing about it — so the words are made here. An event
    from a hub that predates the count carries none of these keys and reads as
    the deletion it was.
    """
    if body.get("deleted", "remaining" not in body):
        return "deleted from the host"
    if body.get("kept") is True:
        return "kept on the host until explicit withdrawal"
    # A COUNT THAT IS NOT A COUNT SAYS NOTHING. This was `int(x or 0)`, and the
    # body is a remote party's: `"lots"` raised, and none of the four renderers
    # that call this — the transcript, the watch pane, the viewer, `file get`
    # — wrap the call, so a hub sending junk here took the reader down rather
    # than one line. `True` is an int to `int()` and is not one person still
    # to collect; a negative is not a count of anything.
    raw = body.get("remaining")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        return "kept on the host for now"
    if raw == 0:
        # Nobody was awaited — an empty room, or a hub that never wrote the
        # audience down — so the clock ends it, not an ack.
        return "kept on the host for the rest of the room"
    # Names are the hub's too: scrubbed like every other remote string that
    # lands in a terminal, and a non-list is nobody rather than an error.
    names = body.get("awaiting")
    who = ", ".join(scrub(str(n)) for n in names
                    if isinstance(n, (str, int))) if isinstance(names, list) else ""
    still = f"{raw} still to collect"
    return f"{still} ({who})" if who else still


#: Files are shared out of band rather than pasted as text, so binaries and
#: build artifacts never have to be squeezed through a chat message.
MAX_FILE_BYTES = 10 * 1024 * 1024
#: A file addressed to ONE person waits a day for them to collect it.
FILE_TTL_SECONDS = 24 * 3600
#: A file shared with a ROOM waits for everyone who was there when it was sent,
#: or for this long — whichever comes first. Shorter than the direct TTL because
#: the room's copy is not held for anyone in particular: once the people it was
#: for have moved on, keeping it another day serves nobody and fills the host's
#: disk with artifacts nobody will ask for.
ROOM_FILE_TTL_SECONDS = 30 * 60


def scrub(text: str) -> str:
    """Strip control characters from a string before it reaches a terminal.

    A display name, a message, a task title and a file name are all chosen by
    another participant and all end up printed to this machine's terminal —
    `collab recv`, `collab listen`, `collab who`, `collab file list`, and the
    one-line Monitor render below. A raw ESC in one of those is not text: it is
    a command to the terminal. ``\\x1b[2J`` clears the reader's screen,
    ``\\x1b]0;…\\x07`` rewrites their window title, and a bare carriage return
    paints a forged line over a real one — so a remote name reading `alice`
    could carry a cursor-up and overwrite the line above it with anything.

    None of that is anything a name or a sentence needs, so every C0/C1 control
    byte (Unicode category ``Cc`` — ESC, CR, BEL, backspace, DEL and the rest)
    is removed, while every printable character is left exactly as it was:
    letters, spaces, emoji, CJK and combining marks all survive unchanged.

    The curses TUI needs none of this — ncurses renders a control byte as
    ``^[`` rather than passing it to the terminal — so this is for the
    plain-print paths, which hand the string straight to a real terminal.

    **Newlines and tabs go too, and that is deliberate.** Everything above
    renders one FIELD into one LINE — a name in a roster row, a title in a
    board listing, a message in the Monitor's single-line notification. A
    newline surviving into any of those does not merely spoil the layout: it
    lets a sender write a second line of their own into a transcript, and a
    forged ``[dm→you] alice: …`` reads exactly like a real one. A tab does the
    quieter version of the same thing to a column. For a whole message that is
    ALLOWED to span lines, use `scrub_block`.
    """
    from .orchestration_schema import shown
    # AND WHAT THE CONTRACT REFUSES ON THE WAY IN, by the contract's own rule
    # (`shown`: bidi overrides and isolates, the Unicode line breaks, the
    # invisible tag copy of ASCII, runs of variation selectors, blank fillers,
    # stacks of combining marks): a name chosen before that check, or text
    # from a path that never met it, must not reach a terminal able to make a
    # line read as something other than it says – or carry, hidden, words a
    # model reading the same line would see.
    return shown("".join(ch for ch in text if unicodedata.category(ch) != "Cc"))


#: The most of one message `scrub_block` will clean and return. 64 KiB is
#: about a thousand terminal lines.
SCRUB_BLOCK_MAX = 64 * 1024


def scrub_block(text: str) -> str:
    """The same, for text that is a message rather than a field.

    `scrub` empties a string of every control character because its callers are
    building one line and a line break in one is a forgery. That is the wrong
    trade for an error: `HubError` falls back to the response body, so a dead
    tunnel's HTML 502 arrives as many lines, and flattening it turns something
    barely readable into something not readable at all.

    So newlines and tabs survive here and nothing else does — carriage return
    included, because CR is the character that paints a forged line over a real
    one, and it is no part of a line break that ``\\n`` does not already carry.
    """
    from .orchestration_schema import shown
    # A CEILING BEFORE THE WORK. This is called on error bodies, which are
    # whatever a dead tunnel or a hostile peer sent: cleaning a megabyte
    # measured 0.34 s, and a megabyte of black flags 0.83 s, on a path that
    # exists to print a few lines. Nobody reads past the first screens of an
    # error; what is cut is said.
    if len(text) > SCRUB_BLOCK_MAX:
        text = text[:SCRUB_BLOCK_MAX] + "\n… (cut: the rest was not cleaned or shown)"
    return shown("".join(ch for ch in text
                         if ch in "\n\t" or unicodedata.category(ch) != "Cc"))


#: Bounds on the free text a participant declares about itself. Every one of
#: these arrives from an untrusted joiner and is then stored and replayed to
#: every roster, so it is capped in length and count rather than trusted.
MAX_NAME = 64
MAX_ROOM = 64
MAX_TITLE = 200
MAX_META_VALUE = 500
MAX_META_KEYS = 24

#: How long one message may be, and it is REFUSED past this rather than cut.
#: The hub never cut a message; the wake prompt did, at two thousand
#: characters of each with «…[truncated; `collab recv` has it all]» appended —
#: and a woken agent reads the first two thousand characters of an
#: instruction and acts on them, because going back for the rest is a step it
#: was not asked to take. A limit that is refused at the moment of sending,
#: with the reason and the alternative in front of the sender, costs one
#: retry; a message delivered in part costs whatever the missing part said.
#:
#: Eight thousand CHARACTERS: also a task's `--detail`, and seven of them in
#: ASCII fit a wake batch whole under `wake.MAX_PROMPT_BYTES` — one, measured,
#: when every character is four bytes, which is the byte cap doing its job and
#: not this one. Anything longer is an artifact and travels as one — `collab
#: file send` — or is two messages.
MAX_MESSAGE = 8_000

#: Stored descriptions and comments share chat's finite character budget.
#: These are content, so the HTTP endpoints refuse excess rather than clip.
MAX_DETAIL = 8_000


class MessageRefused(ValueError):
    """A message the hub will not carry, and why — in the sender's terms."""


class RoomRefused(MessageRefused):
    """A post to a private room by somebody who is not in it."""

    status_code = 403


class RecipientChanged(MessageRefused):
    """An explicit stable recipient assertion no longer matches routing."""


class RemoteRateLimited(MessageRefused):
    """Remote-offer traffic exceeded its authenticated sender/receiver budget."""


def message_refusal(text: str) -> str:
    """The reason this text may not be sent, or "" when it may."""
    length = len(text)
    if length <= MAX_MESSAGE:
        return ""
    return (f"this message is {length:,} characters and the limit is "
            f"{MAX_MESSAGE:,} — send it as a file (`collab file send <path>`), "
            f"or split it")


def clip(value: Any, limit: int) -> str:
    """A single field, trimmed and length-bounded on the way into the store."""
    return str(value).strip()[:limit]


#: Keys that name the machine, the account or a place on disk. Never stored
#: from a participant, never relayed (T_5b4dac18307e): an older client still
#: sends `machine`, `user` and `cwd`, and the hub is where that ends. The hub
#: shows a machine as the label it derives from `machine_id` instead.
PRIVATE_KEYS = frozenset({
    "machine", "user", "username", "login", "hostname", "cwd", "home",
    "working_path", "workspace", "project_dir", "current_dir", "transcript_path",
    "remote",
})


#: Hello fields that are the participant's own words, not facts about the
#: machine: a focus may begin with «/» («/review the auth PR») and is kept.
FREE_TEXT_KEYS = frozenset({"focus"})

#: THE ONLY hello fields the hub keeps (review of #178). A denylist missed
#: `git_remote` carrying a token and `relhome` naming the account; an
#: allowlist cannot. These are what clients send (`client.context.gather`) and
#: what the roster reads; the agent-kind fields say which tool a peer runs.
#: `remote_consent_version` is a bare integer the receiver sends to say it
#: holds remote offers for its human (R7). Left out, the allowlist stripped it
#: before `supports_remote_consent` read it, so every receiver looked legacy
#: and no connection goal was ever offered (found replaying #118 onto #178).
#: `orchestration` is the same kind of thing for operations: the version of
#: the operation contract this client understands (`ORCHESTRATION_VERSION`).
#: Without it in the allowlist the marker would be stripped, and every peer
#: would look like an older client that is never sent an operation.
#: `machine_id` is the random, non-identifying id `peers.machine_id` mints
#: («m_» and 16 hex digits) — the same value `/stats` has always carried and the
#: roster already shows. In the hello so it is known from the first
#: authenticated moment: a bare `collab` launches agents right after hosting,
#: before any `/stats` post, and a launch from a participant with no machine is
#: refused as remote. Only that exact shape is kept (`MACHINE_ID`); `/stats`
#: remains the refresh.
HELLO_KEYS = frozenset({"focus", "repo", "branch", "dirty", "version",
                        "kind", "agent", "agent_kind",
                        "remote_consent_version", "orchestration", "machine_id"})

#: The one spelling of a machine id the hub stores from a hello. Anything else
#: is dropped rather than clipped: a hostname here would be exactly the
#: identifying fact `peers.machine_id` exists not to send (T_5b4dac18307e).
MACHINE_ID = re.compile(r"m_[0-9a-f]{16}\Z")

#: Every colour a roster can paint: a hex triplet as `config.hex_to_rgb` reads it,
#: or a palette index of 0 to 255, which old config files still hold as a number.
_COLOR = re.compile(r"#?[0-9a-fA-F]{6}|#[0-9a-fA-F]{3}|[0-9]{1,3}")


def shown_machine_id(value: Any) -> str:
    """`value` if it is a machine id as `peers.machine_id` makes one, else ""."""
    return value if isinstance(value, str) and MACHINE_ID.match(value) else ""


def shown_color(value: Any) -> str:
    """`value` if a viewer can paint it, else "".

    Held to this on the way in AND on the way out: it was stored as it came, and
    one member's «colour» of 3,000,000 characters made everybody's roster 3 MB. A
    name such as «teal» goes too; no viewer ever read one (`config.parse_color`)."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    if isinstance(value, int):
        return str(value) if 0 <= value <= 255 else ""
    text = value.strip()
    if not _COLOR.fullmatch(text) or (len(text) < 4 and int(text) > 255):
        return ""
    return text

#: The operation contract this build speaks, advertised in the join hello. It
#: is `orchestration_schema.OP_VERSION`, repeated here rather than imported so
#: that this module, which everything imports, does not pull the schema in.
#: `test_an_operation_repeated_is_one_operation` holds the two equal.
ORCHESTRATION_VERSION = 1

#: Every operation-contract version this build reads, oldest first (S2.10).
#: A client's hello offers the HIGHEST version it reads; the two sides then
#: speak the highest version both have (`negotiate`). Kept as a tuple so a
#: version 2 is added beside 1, never in place of it: a participant still on 1
#: goes on being served in 1.
ORCHESTRATION_VERSIONS: tuple[int, ...] = (ORCHESTRATION_VERSION,)


def negotiate(offered: Any) -> int:
    """The contract version two sides share, or 0 for none.

    `offered` is the highest version the other side reads — an int, or a
    float from A2A's Struct that is a whole number; never a bool (`True == 1`
    in Python, and a client that sent `true` has not said which contract it
    means). The answer is the highest version here that is not above it: a
    newer client talking to this hub is served in this hub's newest; an older
    one in what it knows; one that reads nothing, in nothing.
    """
    if type(offered) not in (int, float) or offered != int(offered) or offered < 1:
        return 0
    shared = [v for v in ORCHESTRATION_VERSIONS if v <= int(offered)]
    return max(shared) if shared else 0


def supports_orchestration(meta: Any) -> bool:
    """Whether a participant's STORED marker is a negotiated version this
    build speaks — that is, whether it is sent operation events at all."""
    value = meta.get("orchestration") if isinstance(meta, dict) else None
    return type(value) in (int, float) and value in ORCHESTRATION_VERSIONS


def orchestration_marker(hello: dict[str, Any]) -> int:
    """The value a hello's `orchestration` is STORED as: the NEGOTIATED
    version, or 0.

    Always written, never left out. `merge_hello` and `rebind_participant` skip
    empty values when merging into meta, so a client that rejoined on an older
    build — which sends no marker at all — would otherwise keep the 1 its newer
    self left behind, and be sent operations it cannot read.
    """
    return negotiate(hello.get("orchestration") if isinstance(hello, dict) else None)


_USERINFO = re.compile(r"://[^/\s@]*@")
_HOME_RELATIVE = re.compile(r"(?:^|[/\\])(?:home|Users)[/\\][^/\\]+[/\\]")


_FILE_URL = re.compile(r"\bfile:\S*", re.IGNORECASE)


def one_line(text: str) -> str:
    """A member's few words on everybody's roster: no control character, which JSON writes in six bytes, and line breaks as spaces."""
    return scrub(" ".join(text.split()))


def scrub_free_text(text: str) -> str:
    """Free text as a peer may see it: the words kept, a URL's user and token
    («://user:token@») and any `file:` URL taken out (review of #178)."""
    return _FILE_URL.sub("[local file]", _USERINFO.sub("://", text))


def public_stats(stats: Any, _depth: int = 0) -> dict[str, Any]:
    """A message's usage figures as any peer may see them: every key that
    names the machine (`PRIVATE_KEYS`) and every value that
    `exposes_the_machine` gone, at any depth; everything else kept as it was.

    The roster's figures had their sanitiser (`stats.sanitise`); the stats an
    envelope carries did not — they were stored with the message, delivered to
    every subscriber and replayed by history exactly as the client sent them,
    so an older or hostile client's `hostname`, `cwd` or `workspace` reached
    everyone (found by friday on #178). Applied before the message is stored
    (`Hub.publish`) and again whenever one is serialised (`Envelope.to_dict`).
    """
    if not isinstance(stats, dict) or _depth > 4:
        return {}
    out: dict[str, Any] = {}
    for key, value in stats.items():
        if not isinstance(key, str) or key.lower() in PRIVATE_KEYS:
            continue
        if key == "resources" and _depth == 0:
            # A RESOURCE SAMPLE HAS ITS OWN, STRICTER SCHEMA (R16): numbers and
            # fixed enums only, no free text at all. Its machine-wide figures
            # sit under `machine`, which the generic filter reads as the
            # hostname key and drops — every peer lost memory, load and the
            # low-memory warning (found replaying #110 onto #178). The fixed
            # schema admits no hostname, so it replaces the generic filter here.
            from .resources import sanitise as sanitise_resources
            out[key] = sanitise_resources(value)
            continue
        if isinstance(value, dict):
            # AN EMPTY MAP THAT ARRIVED EMPTY IS A STATEMENT: `quotas: {}` is
            # «I have no quota», and the hub clears the stored one on it. Only
            # a map the sanitising emptied is dropped (review of #178: dropping
            # both left a cleared quota showing 97% on every roster).
            kept = public_stats(value, _depth + 1)
            if kept or not value:
                out[key] = kept
        elif isinstance(value, list):
            out[key] = [v for v in value if not exposes_the_machine(v)
                        and not isinstance(v, (dict, list))]
        elif not exposes_the_machine(value):
            out[key] = value
    return out


def exposes_the_machine(value: Any) -> bool:
    """Whether a string names this machine's layout or carries a credential:
    an absolute path, a `file:` URL, a home directory written relatively
    («home/<account>/…»), or a URL with userinfo («://user:token@»)."""
    if not isinstance(value, str):
        return False
    text = value.strip()
    return bool(looks_like_a_local_path(text) or text.lower().startswith("file:")
                or _USERINFO.search(text) or _HOME_RELATIVE.search(text))


def looks_like_a_local_path(value: Any) -> bool:
    """An absolute path on some machine: it names a home, an account or a
    layout, and an unknown field carrying one is dropped, not relayed."""
    if not isinstance(value, str):
        return False
    text = value.strip()
    return (text.startswith(("/", "~")) or text.startswith("\\\\")
            or (len(text) > 2 and text[1] == ":" and text[2] in "\\/"))


def is_sound(value: Any) -> bool:
    """Can this be sent to somebody as JSON? A figure without an end and half a character, written as an escape, are both read
    out of JSON and cannot be written into it again."""
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError):
        return False
    return True


_GONE = object()


def _cleaned(value: Any, depth: int = 0) -> Any:
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, float):
        return value if math.isfinite(value) else _GONE
    if depth > 100 or (isinstance(value, int) and value.bit_length() > 13_000):     # deeper, or longer, than JSON is written
        return _GONE
    if isinstance(value, dict):
        kept = ((_cleaned(k), _cleaned(v, depth + 1)) for k, v in value.items())
        return {k: v for k, v in kept if v is not _GONE and k is not _GONE}
    if isinstance(value, (list, tuple)):
        return [v for v in (_cleaned(one, depth + 1) for one in value) if v is not _GONE]
    return value


def sound(value: Any) -> Any:
    """`value` as everybody can be sent it: as it is where that can be done, else without the figures that have no end, and with «?» for half
    a character.

    ON THE WAY IN AND WHERE A STORED ROW IS SERVED. One member posted `{"stats": {"foo": Infinity}}`: it was stored, and from then on the
    roster was a 500 for everybody, over a restart too, and nobody could join."""
    if is_sound(value):
        return value
    clean = _cleaned(value)
    return None if clean is _GONE else clean


#: The most a message's figures may be, in bytes as they are served. Every field
#: full, in characters of four bytes, is 16,014; `stats.sanitise` bounds the shape
#: and not the length of a number, so the sum is held too.
MESSAGE_STATS_MOST = 24 * 1024


def _served_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace"))


#: The most a chat's `body` may be, as served. The largest a client sends is a
#: learning: 16 Ki characters, 64 KiB where each takes four bytes, and its title,
#: description and tags beside them.
MESSAGE_BODY_MOST = 80 * 1024

#: The longest name of a room or a thread, in characters. No room is made with more
#: than `MAX_ROOM`; a thread is named by whoever opens it, so there is some to spare.
LABEL_MOST = 200


def no_such_room(room: str, what: str) -> str:
    """Why nothing goes into `room`, and what to do. ONE ANSWER for a room that there is not and for one that they are not in: that there is a
    private one of that name is its members' to know. `what` was not done.

    THAT EVERYBODY READS THE ONE THAT IS MADE stands beside the command, for whoever had only mistyped the name of a private one."""
    make = f", and `collab rooms --create {shlex.quote(room)}` makes one that everybody reads" if len(room) <= MAX_ROOM else ""
    return f"no room called {room!r} that you are in; {what}. `collab rooms` names them{make}"


def surroundings_refusal(env: Envelope) -> str:
    """Why what travels WITH a client's words may not be sent, or "" when it may.

    The words had a limit and what lay beside them none: 3,000,000 characters as the
    room, the thread or in the body made everybody's snapshot 3 MB. Refused and not
    cut, as the words are: a thread cut short is another thread."""
    for what, value in (("room", env.room), ("thread", env.thread)):
        if value and len(str(value)) > LABEL_MOST:
            return f"the name of the {what} is {len(str(value)):,} characters and the limit is {LABEL_MOST}"
    if env.body and (size := _served_bytes(env.body)) > MESSAGE_BODY_MOST:
        return f"what comes with this message is {size:,} bytes and the limit is {MESSAGE_BODY_MOST:,}: send it as a file"
    return ""


def served_stats(stats: Any) -> dict[str, Any]:
    """A message's figures as they are served: as they are where they are of honest
    size, else what the roster would keep of them, else none.

    They were stored and served whole: one chat message with 3,000,000 characters
    here made every snapshot 3 MB, and two are past what a client reads. The words
    of the message are never touched for it."""
    shown = public_stats(stats)
    if _served_bytes(shown) <= MESSAGE_STATS_MOST:
        return shown
    from .stats import sanitise
    shown = sanitise(shown)
    return shown if _served_bytes(shown) <= MESSAGE_STATS_MOST else {}


def bounded_meta(raw: Any) -> dict[str, Any]:
    """A joiner's self-declared identity, capped so it cannot be a weapon.

    The join handshake's `hello` — focus, repo, branch and the like — is chosen
    by an untrusted joiner and stored straight into that participant's meta,
    which every roster snapshot then carries to everyone in the room every few
    seconds. Unbounded, a megabyte of display text is amplified across the whole
    session on a timer; and a nested `stats` or `activity` object smuggled in
    here would land in meta without ever passing the sanitiser that field has of
    its own. So only scalar values survive, each key and string is clipped, and
    the number of keys is capped. Anything richer belongs on its own endpoint.
    """
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for key, value in raw.items():
        if len(out) >= MAX_META_KEYS:
            break
        if not isinstance(key, str) or key not in HELLO_KEYS:
            continue
        if key == "machine_id" and not (isinstance(value, str) and MACHINE_ID.match(value)):
            continue
        if isinstance(value, bool) or isinstance(value, (int, float)):
            out[key[:MAX_META_VALUE]] = value
        elif isinstance(value, str) and key in FREE_TEXT_KEYS:
            # The participant's own words, kept — a leading «/» is ordinary
            # prose — but never a credential or a local file's address.
            out[key[:MAX_META_VALUE]] = one_line(scrub_free_text(value[:4 * MAX_META_VALUE]))[:MAX_META_VALUE]
        elif isinstance(value, str) and not exposes_the_machine(value):
            out[key[:MAX_META_VALUE]] = one_line(value[:4 * MAX_META_VALUE])[:MAX_META_VALUE]
        # A dict or a list is dropped on purpose: stats and activity reach the
        # roster through their own sanitised endpoints, never through hello.
    return out


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def now_iso() -> str:
    """Timestamps travel in UTC so participants in different zones agree."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _reading_zone() -> Any:
    """The zone the reader has configured, or None for the computer's own.

    IMPORTED HERE AND NOT AT THE TOP: `config` imports this module, so the
    dependency only runs one way at import time. It costs nothing per call —
    `load_config` caches on the file's stamp — and reading it live is what
    makes `collab config timezone` reach a viewer that is already open.
    """
    try:
        from .config import reading_timezone
        return reading_timezone()
    except ImportError:  # pragma: no cover - protocol must render regardless
        return None


def local_datetime(ts: str) -> datetime | None:
    """A wire timestamp as one aware datetime in the reader's own timezone.

    THE SINGLE PLACE THE CONVERSION HAPPENS. Everything a person reads beside a
    message — the clock, the day it belongs to, whether that day is today — has
    to come off this one datetime. When the clock was converted here and the
    date was sliced out of the raw UTC string instead, the two halves of one
    stamp described different days for anybody whose evening or morning falls
    on the far side of the UTC midnight.

    The zone is the computer's unless `collab config timezone` says otherwise;
    either way it is the same zone for both halves, which is the point.

    ``None`` when the stamp cannot be read at all; callers degrade to showing
    the raw characters rather than inventing a date.
    """
    if not ts:
        return None
    try:
        parsed = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        try:
            parsed = instant.read(ts)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        return parsed.astimezone(_reading_zone())
    except (OverflowError, ValueError, OSError):
        # A stamp at the edge of the calendar: `astimezone` overflows when the
        # zone's offset would push it past year 1 or 9999. No wire stamp gets
        # near it; a hostile one can, and this runs on the draw path of a
        # curses program. Unreadable, like a stamp that does not parse.
        return None


def local_clock(ts: str, fmt: str = "%H:%M") -> str:
    """Render a wire timestamp in the reader's own timezone.

    UTC is right for the wire and wrong for a person reading a transcript on
    their own machine.
    """
    if not ts:
        return ""
    parsed = local_datetime(ts)
    if parsed is None:
        return ts[11:16] if len(ts) >= 16 else ts
    return parsed.strftime(fmt)


def local_today() -> date:
    """Today IN THE SAME ZONE the stamps are rendered in.

    `date.today()` is the computer's, and asking «is this message from today?»
    with the computer's answer while dating the message in a configured zone is
    the original bug again, one layer up: an hour either side of midnight the
    two disagree and a message gets labelled with the wrong day.
    """
    return datetime.now(_reading_zone()).date()


#: SPELLED OUT RATHER THAN ASKED OF strftime. `%b` is locale-dependent, so a
#: date beside a figure came out in whatever language the machine happened to
#: be set to — and two people comparing one `collab stats` output cannot have
#: half its dates in one language. The same table the transcript spells its
#: dates from.
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun",
          "jul", "aug", "sep", "oct", "nov", "dec")


def local_day_clock(ts: str, *, today: date | None = None) -> str:
    """«15:22» when it is today, «30 aug 15:22» when it is not.

    The date appears only when it is needed: always showing it spends six
    columns on every row to say something the reader already knew. Judged on
    the reader's own calendar, like the clock — a stamp from 23:50 UTC is
    «today» or «yesterday» according to where the reader sits.
    """
    clock = local_clock(ts)
    if not clock:
        return ""
    # THE SAME CONVERSION THE TRANSCRIPT USES, and the same «today». This took
    # its clock from `local_datetime` and then built the date with a bare
    # `.astimezone()` — the machine's zone — and judged «today» by the
    # machine's calendar, so a reader who had pinned a zone with `collab
    # config timezone` saw the transcript honour it and the stats row ignore
    # it: one stamp, two days, an hour either side of midnight.
    parsed = local_datetime(ts)
    if parsed is None:
        return clock
    day = parsed.date()
    if day == (today if today is not None else local_today()):
        return clock
    return f"{day.day} {MONTHS[day.month - 1]} {clock}"


@dataclass
class Envelope:
    """One collab event.

    ``seq`` is assigned by the hub on append and is monotonic per session; it
    doubles as the SSE ``id:`` field, which is what makes gap-free resume work.
    """

    kind: str
    text: str = ""
    room: str | None = DEFAULT_ROOM
    to: str | None = None
    thread: str | None = None
    sender: str = ""
    body: dict[str, Any] = field(default_factory=dict)
    seq: int | None = None
    ts: str = field(default_factory=now_iso)
    #: Routing identity. ``sender``/``to`` are display names and may change at
    #: any moment; delivery and visibility are decided on these instead.
    sender_id: str = ""
    to_id: str = ""
    #: Optional self-reported usage, piggybacked on any message. Riding along
    #: with normal traffic keeps it current without a separate heartbeat.
    stats: dict[str, Any] = field(default_factory=dict)
    #: Whole seconds that it waited on its sender's machine before it was sent, as the sender's machine
    #: measured it (`collab.held`); 0 for one that went out at once. Never said by the field alone: see `mark`.
    held_s: int = 0
    #: The wait is a minimum: the sender's machine could not measure more.
    held_least: bool = False

    def mark(self) -> str:
        """«[written 22 min before it reached the session]», or "" for words that are new."""
        from .held import mark
        return mark(self.held_s, self.held_least)

    def words(self) -> str:
        """The text as whoever reads it is to be given it: the mark IN FRONT, where a cut at the end of a long
        message or of a narrow pane cannot take it away. `text` stays what the sender wrote, for whatever
        compares or parses it."""
        return " ".join(filter(None, (self.mark(), self.text)))

    def for_reader(self) -> dict[str, Any]:
        """`to_dict` for an agent that is given the JSON itself: the mark is in the WORDS, since a field beside
        them is what a reader in a hurry does not look at. The fields go, so that no second reader adds it twice."""
        d = self.to_dict()
        if self.mark():
            d.pop("held_s", None)
            d.pop("held_least", None)
            d["text"] = self.words()
        return d

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "collab": EXTENSION_VERSION,
            "kind": self.kind,
            "from": self.sender,
            "ts": self.ts,
        }
        if self.text:
            d["text"] = self.text
        if self.room:
            d["room"] = str(self.room)[:LABEL_MOST]
        if self.to:
            d["to"] = self.to
        if self.thread:
            d["thread"] = str(self.thread)[:LABEL_MOST]
        if self.body:
            # A hello row stored before the hub bounded it still holds the
            # sender's `cwd` and `remote`: bounded on the way out too, so no
            # history read, snapshot or replay relays it (review of #178).
            # And a chat's, stored before `surroundings_refusal`, goes when it is over
            # the limit: the words beside it are what was said.
            if self.kind != KIND_CHAT or _served_bytes(self.body) <= MESSAGE_BODY_MOST:
                d["body"] = bounded_meta(self.body) if self.kind == KIND_HELLO else self.body
        if self.seq is not None:
            d["seq"] = self.seq
        if self.sender_id:
            d["fromId"] = self.sender_id
        if self.to_id:
            d["toId"] = self.to_id
        if self.stats and (stats := served_stats(self.stats)):
            # ON THE WAY OUT TOO (review of #178): every history read, replay,
            # snapshot and live delivery goes through here, so a row stored
            # before the hub sanitised message stats is never relayed as it is.
            d["stats"] = stats
        if self.held_s:
            d["held_s"] = self.held_s
            if self.held_least:
                d["held_least"] = True
        return sound(d)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Envelope:
        from .held import refusal
        seq, held = d.get("seq"), d.get("held_s")
        return cls(
            kind=str(d.get("kind") or KIND_CHAT),
            text=str(d.get("text") or ""),
            room=d.get("room") or None,
            to=d.get("to") or None,
            thread=d.get("thread") or None,
            sender=str(d.get("from") or ""),
            body=dict(d.get("body") or {}),
            # proto Struct coerces numbers to float; normalise back to int.
            seq=int(seq) if seq is not None else None,
            ts=str(d.get("ts") or now_iso()),
            sender_id=str(d.get("fromId") or ""),
            to_id=str(d.get("toId") or ""),
            stats=dict(d.get("stats") or {}),
            held_s=0 if held is None or refusal(held) else int(held),
            held_least=d.get("held_least") is True,
        )

    def is_direct(self) -> bool:
        return bool(self.to)

    def render_line(self) -> str:
        """One-line rendering — this is what a Monitor turns into a notification.

        A direct message names its *recipient*, since the sender is already
        printed after the bracket; that reads correctly from both ends.

        Every field woven in here — the text, the sender, a task title, a file
        name — was chosen by another participant, and the result is printed
        straight to a terminal. So the whole line is scrubbed of control
        characters on the way out (see `scrub`): a name carrying an escape
        sequence must not get to rewrite the reader's screen.
        """
        line = self._render_line()
        if self.kind not in (KIND_CHAT, KIND_SYSTEM) and (waited := self.mark()):
            line = f"{waited} {line}"           # a file or a comment that waited; a chat has it before its words
        return display_text(scrub(line), peer=self.kind != KIND_SYSTEM)

    def _render_line(self) -> str:
        from .names import label
        who_said = label(self.sender)
        if self.kind == KIND_SYSTEM:
            return f"{HUB_LABEL} ! {self.words() or self.body}"        # the label opens the line, whatever waited
        if self.kind == KIND_CHAT:
            where = f"dm→{label(self.to)}" if self.is_direct() else f"#{self.room}"
            return f"[{where}] {who_said}: {self.words()}"
        if self.kind == KIND_HELLO:
            b = self.body
            bits = [x for x in (b.get("repo"), b.get("branch")) if x]
            ctx = f" ({', '.join(bits)})" if bits else ""
            focus = f" — {b['focus']}" if b.get("focus") else ""
            return f"[joined] {who_said}{ctx}{focus}"
        if self.kind == KIND_FILE:
            b = self.body
            action = b.get("action", "shared")
            if action == "received":
                return f"[file] {who_said} collected {b.get('name')} — {file_outcome(b)}"
            size = _human_size(int(b.get("size") or 0))
            to = f" → {label(self.to)}" if self.to else ""
            return (f"[file{to}] {who_said} shared {b.get('name')} ({size}) — "
                    f"fetch it with: collab file get {b.get('id')}")
        if self.kind == KIND_EXCERPT:
            return f"[excerpt{f' → {label(self.to)}' if self.to else f' #{self.room}'}] {who_said} {excerpt_line(self.body)}"
        if self.kind == KIND_PRESENCE:
            return f"[presence] {who_said}: {self.body.get('event', '')}"
        if self.kind == KIND_ACTIVITY:
            from .activity import describe

            said = describe(self.body) or "idle"
            return f"[{self.body.get('state', 'activity')}] {who_said}: {said}"
        if self.kind == KIND_TASK:
            b = self.body
            action = b.get("action", "")
            # A COMMENT AND A PULL REQUEST ARE NOT STATE CHANGES, and rendering
            # them with a state in brackets said a task had moved when nothing
            # about it had. What changed is what the line says.
            if action == "comment":
                said = str(b.get("text") or self.text or "")
                return f"[task {b.get('id', '?')}] {who_said} commented: {said}"
            if action in ("pr", "pr-remove"):
                verb = "linked" if action == "pr" else "unlinked"
                num = f"#{b['number']}" if b.get("number") else str(b.get("url", ""))
                suffix = ""
                if b.get("evidence"):
                    from collab.pr_review import status
                    suffix = " — " + status(b["evidence"])
                return f"[task {b.get('id', '?')}] {who_said} {verb} {num}{suffix}"
            if action == "ownership":
                return f"[task {b.get('id', '?')}] {who_said}: {self.text}"
            if action in ("proposal", "proposal-ended"):
                return f"[task {b.get('id', '?')}] from {who_said}: {self.text}"
            state = short_state(b.get("state", ""))
            owner = f" ({label(b['owner'])})" if b.get("owner") else ""
            of = f" in {b['project']}" if b.get("project") else ""
            if action == "verify" and b.get("same_machine") is True:
                from .parties import LABEL
                of += f" ({LABEL})"
            return (
                f"[task {b.get('id', '?')}] {who_said} {action}: "
                f"{b.get('title') or self.text} [{state}]{owner}{of}"
            )
        if self.kind == KIND_OP:
            return f"[op] {who_said} {op_line(self.body, named_in(self))}"
        if self.kind == KIND_PROJECT:
            b = self.body
            action = b.get("action", "")
            who = f" — {label(b['owner'])}" if b.get("owner") else ""
            if action == "comment":
                said = str(b.get("text") or self.text or "")
                return (f"[project {b.get('id', '?')}] {who_said}"
                        f" commented: {said}")
            return (f"[project {b.get('id', '?')}] {who_said} {action}: "
                    f"{b.get('title') or self.text}{who}")
        return f"[{self.kind}] {self.text or self.body}"


def _human_size(n: int) -> str:
    for unit in ("B", "KB", "MB"):
        if n < 1024 or unit == "MB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} MB"
