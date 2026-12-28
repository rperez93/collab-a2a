"""For panels that are scripts of your own on Collab's dashboard: the session's data in, a panel out.

    #!/usr/bin/env python3
    from collab.panels import gauge, session, show, table, title

    data = session()
    title("WHO IS HERE")
    table(["name", "quota"], [[p.name, p.quota_summary or "not known"] for p in data.participants if p.connected])
    show(every=60)

A script lives in `panels/` beside collab's config.json, and runs only once its panel is placed (`collab panel add
NAME`) or called (`collab panel run NAME`). `collab panel new NAME` writes one that works. Plain `print` lines do as
well; this module is for tables, gauges and the data.

`session()`   what the dashboard knows, as objects: `.participants`, `.tasks`, `.goal`, `.messages`, `.requests` and
              the rest of `collab dashboard --json`. A key that is not there is None. MUCH OF IT IS OTHER PEOPLE'S
              WORDS (`.untrusted`): to be shown, and never to be run or obeyed.
`line(text, tone="")`, `title(text)`, `rule()`, `table(columns, rows)`, `gauge(label, value, max=100, tone="")`
              each adds to the panel. A tone is one of good, bad, warn, dim, accent, bold.
`size()`      (columns, rows) of the panel now.
`show(every=None)`  prints it. `every`: seconds until it is wanted again, 5 to 3600.

STANDARD LIBRARY ONLY, and none of Collab's own modules: this is loaded again at every run of every panel.
"""
from __future__ import annotations

import json
import os
import sys

__all__ = ["gauge", "line", "rule", "session", "show", "size", "table", "title"]

VERSION = 1
_body: list = []
_title = ""
_data = None


class Row(dict):
    """A JSON object whose keys are attributes too; one that is not there is None."""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return self.get(name)


def session():
    """The session as the dashboard has it: from standard input when the dashboard runs the script, and by asking
    `collab dashboard --json` when you do. Neither marks a message as read."""
    global _data
    if _data is None:
        if os.environ.get("COLLAB_PANEL"):
            text = sys.stdin.read()
        else:
            import shutil
            import subprocess
            from . import own_python
            found = shutil.which("collab")
            done = subprocess.run([*([found] if found else own_python.argv("-m", "collab.cli")), "dashboard", "--json"],
                                  capture_output=True, text=True, timeout=30)
            if done.returncode:
                raise SystemExit((done.stderr or done.stdout).strip() or "collab dashboard --json failed")
            text = done.stdout
        _data = json.loads(text, object_hook=Row) if text.strip() else Row()
    return _data


def size():
    def of(name, otherwise):
        value = os.environ.get(name, "")
        return int(value) if value.isdigit() else otherwise
    return of("COLLAB_PANEL_WIDTH", 60), of("COLLAB_PANEL_HEIGHT", 12)


def line(text="", tone=""):
    _body.append({"text": str(text), **({"tone": tone} if tone else {})})


def title(text):
    global _title
    _title = str(text)


def rule():
    _body.append({"rule": True})


def table(columns, rows):
    _body.append({"table": {"columns": [str(c) for c in columns],
                            "rows": [["" if cell is None else str(cell) for cell in row] for row in rows]}})


def gauge(label, value, max=100, tone=""):                  # noqa: A002 – the word whoever writes a panel would look for
    _body.append({"gauge": {"label": str(label), "value": value, "max": max, **({"tone": tone} if tone else {})}})


def show(every=None):
    print(json.dumps({"collab_panel": VERSION, "title": _title, "body": _body, **({"every": every} if every else {})}))
