"""`collab layout`: change how the dashboard is arranged, from outside it (D4.4).

    collab layout show [--json]
    collab layout "hide scene; move team left tasks 33%; move conversation below all 30%"
    collab layout undo

THE SAME WORDS AS THE DASHBOARD'S `:` LINE, by the same parser, check and write (`client/layout_commands.py`). A person
says «put the agents on the left»; their own agent turns that into this, from the skill `collab-watch`. An open
dashboard draws what was saved.

NOTHING IS OVERWRITTEN THAT WAS NOT READ: `show` gives the layout's revision, and `--revision` refuses the change if it
is another by then. Without it the change is made to the layout as it is at that moment. «Saved» is said once it is.

NOT FROM HERE: «for this session», which lives in one open dashboard and is typed on its `:` line; and `reload` and
`merge`, which answer a refusal there.
"""
from __future__ import annotations

import json
from typing import Any


def add_parser(sub: Any, func: Any) -> None:
    from .client.layout_commands import USAGE
    p = sub.add_parser("layout", help="show or change how the dashboard is arranged, in the words of its `:` line")
    p.add_argument("change", nargs="+", metavar="CHANGE", help="`show`, `undo`, or changes separated by «;»: "
                   + USAGE.replace("%", "%%") + "; a target may be `all`; a panel may be my:NAME")
    p.add_argument("--revision", default="", metavar="ID", help="change it only if it is still the one that `show` gave")
    p.add_argument("--json", action="store_true", help="print the answer as JSON")
    p.set_defaults(func=func)


def run(args: Any) -> int:
    from .cli import dim, fail, ok
    from .client import layout, layout_commands as commands
    from .client.dashboard import DEFAULT
    text = " ".join(args.change).strip()
    now = commands.Commands(default=DEFAULT)
    before = commands.revision(now.baseline)

    def answer(done: bool, said: str) -> int:
        after = commands.revision(now.read())
        if args.json:
            print(json.dumps({"done": done, "said": said, "revision": after}))
        else:
            (ok if done else fail)(said)
        return 0 if done else 1
    if text == "show":
        record = now.current()
        if args.json:
            print(json.dumps({"revision": before, "layout": record.to_dict(), "panels": list(layout.PANELS)}))
            return 0
        for line in _drawn(record.default):
            print("  " + line)
        for name in ("tmux", "ghostty"):
            if (tree := getattr(record, name)) is not None:
                print(dim(f"  in {name}:"))
                for line in _drawn(tree):
                    print("    " + line)
        print(dim(f"  hidden: {', '.join(record.hidden) or 'none'} · revision {before}"))
        return 0
    if args.revision and args.revision != before:
        return answer(False, f"layout NOT applied: it was changed since; it is at {before} now. Read it again (`collab layout show`)")
    try:
        changes = [commands.parse(part) for part in text.split(";") if part.strip().strip(":")]
    except commands.CommandError as exc:
        return answer(False, f"not a layout command: {exc}")
    if any(c.session for c in changes):
        return answer(False, "«for this session» is one open dashboard's: type it there, on its `:` line")
    if any(c.op in ("reload", "merge") for c in changes):
        return answer(False, "reload and merge answer an open dashboard's refusal: type them there, on its `:` line")
    said = now.run(text)
    return answer(said.startswith(("layout saved", "layout restored")), said)


def _drawn(node: Any, share: str = "") -> list[str]:
    from .client.layout import Panel
    if isinstance(node, Panel):
        return [share + node.name]
    out = [share + ("side by side" if node.direction == "columns" else "one above the other")]
    for child, size in zip(node.children, node.sizes):
        out += ["  " + line for line in _drawn(child, f"{size}% ")]
    return out
