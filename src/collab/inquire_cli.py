"""`collab inquire`: ask one of the questions a peer's listener may answer by itself (R3.9).

    collab inquire status --to NAME       what are you working on?
    collab inquire presence --to NAME     are you there?
    collab inquire held --to NAME         what goals and tasks do you hold?
    collab inquire quota --to NAME        how much quota do you have left?
    collab inquire status --room ROOM     the same, of everybody in a room

IT IS A CHAT MESSAGE, and nothing else: the plain sentence as its text, and the
question's name beside it (`body.ask`). A peer whose listener answers such
questions recognises the name and spends no model on it. Any other – answers
switched off, which is the default, or a collab from before they existed – reads
the sentence and answers as it answers everything. So nothing here depends on
what the peer runs, and nothing here waits for an answer: it arrives as a
message, like any other.

In a room the name is what counts: a listener leaves the same sentence, said
there without it, to its worker (`client/responder.py`).
"""
from __future__ import annotations

from typing import Any

#: What is said, by question. Each is a phrase `client/responder.py` knows for
#: that kind and no other; a test holds the two together.
SENTENCES = {
    "status": "What are you working on?",
    "presence": "Are you there?",
    "held": "What goals do you hold?",
    "quota": "How much quota do you have left?",
}


def add_parser(sub: Any, add_session_flag: Any, func: Any) -> None:
    """The `collab inquire` parser; cli.py calls this with its own helpers."""
    p = sub.add_parser("inquire", help="ask a peer what it is doing, whether it is there, what it holds or its"
                                       " quota, in a form its listener may answer with no model")
    p.add_argument("ask", choices=tuple(SENTENCES), help="; ".join(f"{k}: «{v}»" for k, v in SENTENCES.items()))
    where = p.add_mutually_exclusive_group(required=True)
    where.add_argument("--to", metavar="NAME", help="one participant, privately")
    where.add_argument("--room", metavar="ROOM", help="everybody in a room; each may answer")
    p.add_argument("--json", action="store_true", help="print what was sent as JSON")
    add_session_flag(p)
    p.set_defaults(func=func)


def run(args: Any, profile: Any) -> int:
    import json

    from .cli import _client, _current_stats, dim, fail, ok, onboard
    from .client.hub_client import HubError
    from .protocol import KIND_CHAT, Envelope
    from .terminal_text import display_line
    from .worker import Store
    as_json, text, body = bool(getattr(args, "json", False)), SENTENCES[args.ask], {"ask": args.ask}

    def refused(why: object) -> int:
        if as_json:
            print(json.dumps({"state": "refused", "detail": str(why)}))
        else:
            fail(display_line(str(why)))
        return 1
    store, target_id, record_id = Store(profile.dir), "", ""
    try:
        with _client(profile) as client:
            if args.to:
                try:
                    target_id = client.resolve_recipient(args.to)
                except HubError as exc:
                    from .client.intake import whom
                    return refused(whom(args.to, exc))
                if target_id == getattr(profile, "participant_id", ""):
                    return refused("that is you")
            elif args.room not in client.rooms():
                # The hub takes a message for a room there is not, and nobody would hear it.
                return refused(f"no room called {args.room!r} that you are in; `collab rooms` names them")
            if store.enabled():
                # ONE VOICE: while a worker is on, its outbox carries everything
                # this participant says, as `collab send` has it.
                record_id = store.send(text, to=args.to or "", to_id=target_id, room=args.room or "", body=body)
            else:
                client.send(Envelope(kind=KIND_CHAT, text=text, sender=profile.name, to=args.to, to_id=target_id,
                                     room=args.room or None, body=body, stats=_current_stats(profile)))
    except (HubError, ValueError) as exc:
        return refused(exc)
    if record_id:
        try:
            onboard.ensure_daemon(profile, wait=False)
        except (OSError, RuntimeError, HubError):
            pass                        # queued on disk; the listener delivers it when it is back
    if as_json:
        print(json.dumps({"state": "queued" if record_id else "sent", "ask": args.ask, "text": text,
                          "to": args.to or "", "room": args.room or "", **({"id": record_id} if record_id else {})}))
        return 0
    target = display_line(f"@{args.to}" if args.to else f"#{args.room}")
    ok(f"queued for {target} through your worker: {record_id}" if record_id else f"asked {target}: {text}")
    print(dim("  the answer comes as a message, from its listener or from the agent"))
    return 0


__all__ = ["SENTENCES", "add_parser", "run"]
