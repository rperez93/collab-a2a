"""Changing the dashboard layout with typed commands – and never calling it saved early.

Plan section 3, «Changing the layout by talking», row D4.4 (mechanics). The
words a person types on the dashboard's ``:`` line are parsed into a TYPED
``LayoutChange``. FREE SENTENCES ARE THEIR OWN AGENT'S to turn into these: it runs
``collab layout "…"`` (``layout_cli``), which is this module again, so there is one parser,
one check and one way to save. No model turn of the listener's is spent on it.

The path, in this order, every time:

1. parse the command into a ``LayoutChange`` (a typo is refused with usage);
2. apply it to the record in effect and VALIDATE the result with
   ``LayoutRecord.from_dict`` – a refusal names the node and the reason, and
   nothing changes;
3. redraw: the new record becomes the viewer's override at once;
4. unless the change is «for this session», compare the stored value with
   the one this viewer last read – if another terminal changed it, refuse
   with «reload» (take theirs) or «merge» (re-apply this change on theirs);
5. write the setting through the registry setter
   (``runtime_settings.set_value``);
6. ONLY THEN say ``layout saved for <backend>``. A failed write says
   ``layout applied, NOT saved: <reason>``, and the settings file is as it
   was – the write is the registry's, which writes whole files or nothing.

Public surface
--------------

``LayoutChange(op, panel="", side="", target="", size=None, backend="", session=False)``
``parse(text) -> LayoutChange`` (``CommandError`` with usage on a typo)
``apply_change(record, change) -> LayoutRecord`` – pure, validated
``Commands(read=…, write=…, on_apply=…)`` – ``run(text) -> str`` and
``execute(change) -> str``, plus ``current()``.

Commands (``panel`` and ``target`` are panel names; sizes are percent):

    place <panel> left|right|above|below <target> [<n>%]
    move <panel> left|right|above|below <target> [<n>%]
    resize <panel> <n>%
    stack <panel> under <target>
    hide <panel>
    restore <panel> [left|right|above|below <target> [<n>%]]
    panel add <name> [left|right|above|below <target> [<n>%]]    a script of your own: my:<name>
    panel remove <name>          take it off again; the file stays
    undo                         the previous saved layout (ten steps, whoever saved it here)
    reload | merge               after a stale-edit refusal

``<target>`` may be ``all``: beside or under everything there is. Several changes in one line are
separated by «;», and are saved as one or not at all.

and any change may end with ``for tmux only``, ``for ghostty only`` or
``for this session`` (applied in memory, never written, gone when the
viewer closes).
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import re
from typing import Any, Callable

from . import layout
from .layout import LayoutError, LayoutRecord, Node, Panel, Split
from ..private_dirs import private_text

OPS = ("place", "move", "resize", "stack", "hide", "restore", "remove", "undo", "reload", "merge")
#: The target that is no panel: the whole of what is placed.
ALL = "all"
SIDES = ("left", "right", "above", "below")
#: Saved layouts this viewer can go back to.
HISTORY = 10
USAGE = ("place|move <panel> left|right|above|below <target> [n%] · resize <panel> n% · "
         "stack <panel> under <target> · hide <panel> · restore <panel> · panel add|remove <name> · undo · "
         "… for tmux only | for ghostty only | for this session")


class CommandError(ValueError):
    """A command that could not be parsed; the message carries the usage."""


@dataclass(frozen=True)
class LayoutChange:
    op: str
    panel: str = ""
    side: str = ""
    target: str = ""
    size: int | None = None
    #: "" for the default tree, else "tmux" or "ghostty".
    backend: str = ""
    #: In memory for this viewer only; never written.
    session: bool = False


def parse(text: str) -> LayoutChange:
    words = text.strip().lstrip(":").split()
    backend, session = "", False
    if len(words) >= 3 and words[-3] == "for" and words[-1] == "only" and words[-2] in ("tmux", "ghostty"):
        backend, words = words[-2], words[:-3]
    elif len(words) >= 3 and words[-3:] == ["for", "this", "session"]:
        session, words = True, words[:-3]
    if words[:1] == ["panel"]:
        # YOUR OWN ONES, by the name of the file: at the foot of everything unless said otherwise.
        if len(words) < 3 or words[1] not in ("add", "remove") or words[1] == "remove" and len(words) > 3:
            raise CommandError("panel add <name> [left|right|above|below <target> [n%]] · panel remove <name>")
        own = words[2] if words[2].startswith("my:") else f"my:{words[2]}"
        words = ["remove", own] if words[1] == "remove" else ["place", own, *(words[3:] or ["below", ALL, "25%"])]
    if not words or words[0] not in OPS:
        raise CommandError(f"unknown layout command; {USAGE}")
    op, rest = words[0], words[1:]

    def size(word: str) -> int:
        match = re.fullmatch(r"([0-9]{1,2})%?", word)
        if match is None or not 1 <= int(match.group(1)) <= 99:
            raise CommandError(f"a size is a percentage from 1 to 99, not {word!r}")
        return int(match.group(1))

    def panel(word: str) -> str:
        if not layout.known(word):
            raise CommandError(f"unknown panel {word!r}; panels: {', '.join(layout.PANELS)}, my:NAME")
        return word

    def target(word: str) -> str:
        return word if word == ALL else panel(word)

    try:
        if op in ("undo", "reload", "merge"):
            if rest:
                raise CommandError(f"{op} takes nothing more")
            return LayoutChange(op, backend=backend, session=session)
        if op in ("place", "move") or (op == "restore" and len(rest) > 1):
            if len(rest) not in (3, 4) or rest[1] not in SIDES:
                raise CommandError(f"{op} <panel> left|right|above|below <target> [n%]")
            return LayoutChange(op, panel(rest[0]), rest[1], target(rest[2]),
                                size(rest[3]) if len(rest) == 4 else None, backend, session)
        if op == "resize":
            if len(rest) != 2:
                raise CommandError("resize <panel> <n>%")
            return LayoutChange(op, panel(rest[0]), size=size(rest[1]), backend=backend, session=session)
        if op == "stack":
            if len(rest) != 3 or rest[1] != "under":
                raise CommandError("stack <panel> under <target>")
            return LayoutChange(op, panel(rest[0]), "below", panel(rest[2]), 50, backend, session)
        if len(rest) != 1:
            raise CommandError(f"{op} <panel>")
        return LayoutChange(op, panel(rest[0]), backend=backend, session=session)
    except CommandError:
        raise
    except IndexError as exc:
        raise CommandError(USAGE) from exc


def _as_one(changes: list[LayoutChange]) -> list[LayoutChange]:
    """Several changes in one line: each for the terminal, and for as long, as the last of them says."""
    if any(c.op in ("undo", "reload", "merge") for c in changes):
        raise CommandError("undo, reload and merge stand alone")
    last = changes[-1]
    if any(c.backend not in ("", last.backend) or c.session and not last.session for c in changes):
        raise CommandError("one line is for one terminal, or for this session: say it once, at the end")
    return [replace(c, backend=last.backend, session=last.session) for c in changes]


# --- tree surgery -------------------------------------------------------------------

def _remove(node: Node, name: str) -> Node | None:
    """The tree without ``name``; a split left with one child becomes that child."""
    if isinstance(node, Panel):
        return None if node.name == name else node
    kept = [(child, size) for child, size in
            ((_remove(c, name), s) for c, s in zip(node.children, node.sizes)) if child is not None]
    if not kept:
        return None
    if len(kept) == 1:
        return kept[0][0]
    return Split(node.direction, _normalise([s for _c, s in kept]), tuple(c for c, _s in kept))


def _normalise(sizes: list[int]) -> tuple[int, ...]:
    """Whole numbers summing to 100, in the same proportions (largest remainder)."""
    total = sum(sizes)
    exact = [s * 100 / total for s in sizes]
    whole = [max(int(e), 1) for e in exact]
    order = sorted(range(len(sizes)), key=lambda i: whole[i] - exact[i])
    i = 0
    while sum(whole) < 100:
        whole[order[i % len(order)]] += 1
        i += 1
    while sum(whole) > 100:
        j = max(range(len(whole)), key=lambda k: whole[k])
        whole[j] -= 1
    return tuple(whole)


def _insert(node: Node, target: str, panel: str, side: str, size: int) -> tuple[Node, bool]:
    if isinstance(node, Panel):
        if node.name != target:
            return node, False
        direction = "columns" if side in ("left", "right") else "rows"
        first = side in ("left", "above")
        children = (Panel(panel), node) if first else (node, Panel(panel))
        sizes = (size, 100 - size) if first else (100 - size, size)
        return Split(direction, sizes, children), True
    out, done = [], False
    for child in node.children:
        if not done:
            child, done = _insert(child, target, panel, side, size)
        out.append(child)
    return replace(node, children=tuple(out)), done


def _beside_all(node: Node, panel: str, side: str, size: int) -> Node:
    """`panel` beside everything else. INTO THE OUTERMOST SPLIT where that runs the same way: nested instead, each
    panel put at the foot made a level more, and the fourth was refused as too deep."""
    direction, first = "columns" if side in ("left", "right") else "rows", side in ("left", "above")
    if isinstance(node, Split) and node.direction == direction and len(node.children) < layout.MAX_CHILDREN:
        rest = [max(round(s * (100 - size) / 100), 1) for s in node.sizes]
        rest[rest.index(max(rest))] += 100 - size - sum(rest)
        sizes, children = ((size, *rest), (Panel(panel), *node.children)) if first else ((*rest, size), (*node.children, Panel(panel)))
        return Split(direction, sizes, children)
    children = (Panel(panel), node) if first else (node, Panel(panel))
    return Split(direction, (size, 100 - size) if first else (100 - size, size), children)


def _resize(node: Node, panel: str, size: int) -> tuple[Node, bool]:
    if isinstance(node, Panel):
        return node, False
    names = [c.name if isinstance(c, Panel) else None for c in node.children]
    if panel in names:
        index = names.index(panel)
        others = [s for i, s in enumerate(node.sizes) if i != index]
        rest = _normalise(others) if others else ()
        scaled = [max(round(s * (100 - size) / 100), 1) for s in rest]
        sizes = scaled[:index] + [size] + scaled[index:]
        sizes[-1 if index != len(sizes) - 1 else 0] += 100 - sum(sizes)
        if min(sizes) <= 0:
            raise LayoutError(f"{panel}: {size}% leaves no room for the panels beside it")
        return replace(node, sizes=tuple(sizes)), True
    out, done = [], False
    for child in node.children:
        if not done:
            child, done = _resize(child, panel, size)
        out.append(child)
    return replace(node, children=tuple(out)), done


def apply_change(record: LayoutRecord, change: LayoutChange) -> LayoutRecord:
    """The record after ``change``, validated as any stored record is. Pure."""
    tree = record.tree_for(change.backend)
    hidden = list(record.hidden)
    placed = layout.panels_in(tree)
    op, name = change.op, change.panel
    if op in ("place", "move", "restore", "stack") and change.target not in ("", ALL, *placed):
        raise LayoutError(f"{change.target} is not on screen to place {name} beside")
    if op == "place" and name in placed:
        raise LayoutError(f"{name} is already placed; use «move {name} …»")
    if op in ("move", "resize", "hide", "remove") and name not in placed:
        raise LayoutError(f"{name} is not placed" + ("; use «restore»" if name in hidden else ""))
    if op == "restore" and (name in placed or (name not in hidden and not change.backend)):
        raise LayoutError(f"{name} is not hidden")
    if op in ("move", "hide", "remove"):
        if name == change.target:
            raise LayoutError(f"{name} cannot be placed beside itself")
        tree = _remove(tree, name)
        if tree is None:
            raise LayoutError(f"hiding {name} would leave the dashboard empty")
    if op == "hide" and not change.backend:
        # `hidden` is the whole record's. A change for one terminal only
        # takes the panel out of that terminal's tree – unplaced is unshown –
        # and must not hide it in the others.
        hidden.append(name)
    if op == "restore" and name in hidden:
        hidden.remove(name)
    if op in ("place", "move", "stack") or (op == "restore" and change.target):
        if change.target == ALL:
            tree, done = _beside_all(tree, name, change.side, change.size or 30), True
        else:
            tree, done = _insert(tree, change.target, name, change.side, change.size or 30)
        if not done:
            raise LayoutError(f"{change.target} is not on screen")
    elif op == "restore":
        tree = Split("rows", (75, 25), (tree, Panel(name)))
    elif op == "resize":
        tree, done = _resize(tree, name, change.size or 50)
        if not done:
            raise LayoutError(f"{name} has no split to be resized in")
    data = record.to_dict()
    data["hidden"] = [h for h in hidden if h not in layout.panels_in(tree)]
    data[change.backend or "default"] = tree.to_dict()
    return LayoutRecord.from_dict(data)


# --- the controller ---------------------------------------------------------------------

def _read_stored() -> Any:
    from ..config import load_config
    return load_config().get("dashboard_layout")


def _write_stored(value: Any) -> None:
    """Through the registry: its parser validates, its writer writes whole files."""
    if value is None:
        from ..config import unset_setting
        unset_setting("dashboard_layout")     # undo back to «unset – follow the watch settings»
        return
    from ..runtime_settings import set_value
    set_value("dashboard_layout", value)


def revision(value: Any) -> str:
    """What a stored layout is told apart by; "unset" where there is none."""
    import hashlib
    import json
    return "unset" if value is None else hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:12]


class History:
    """The saves that can be undone: what each found and what it left, the newest last.

    IN A FILE BESIDE THE SETTINGS, and no longer in the viewer: a person says «undo that» of what their agent saved by
    `collab layout`, and of a change that they made in a dashboard since closed. A save that cannot be noted here is
    a save all the same, and is only not undone."""

    def __init__(self, path: Any = None) -> None:
        self.path = path
        self._rows: list[list[Any]] = []

    def rows(self) -> list[list[Any]]:
        import json
        if self.path is None:
            return self._rows
        try:
            found = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return []
        return [r for r in found if isinstance(r, list) and len(r) == 2][-HISTORY:] if isinstance(found, list) else []

    def keep(self, rows: list[list[Any]]) -> None:
        import json
        self._rows = rows[-HISTORY:]
        if self.path is None:
            return
        from ..atomic import discard, scratch
        tmp = scratch(self.path)
        try:
            private_text(tmp, json.dumps(self._rows), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass
        finally:
            discard(tmp)


def _history() -> History:
    from ..config import global_config_path
    return History(global_config_path().parent / "layout-history.json")


class Commands:
    """One viewer's layout commands, or one command's: its baseline, its session override, and the undo they share."""

    def __init__(self, *, read: Callable[[], Any] = _read_stored,
                 write: Callable[[Any], None] = _write_stored,
                 default: LayoutRecord | None = None, history: History | None = None,
                 on_apply: Callable[[LayoutRecord | None], None] | None = None,
                 drawn: Callable[[], str | None] | None = None) -> None:
        self.read, self.write, self.on_apply = read, write, on_apply or (lambda record: None)
        self.default = default
        #: The saved setting that the last painted frame was laid out from, as `repr`; None where there is no screen.
        self.drawn = drawn
        self.baseline = self.read()
        self.session: LayoutRecord | None = None
        self.history = history or (_history() if read is _read_stored else History())
        self.pending: tuple[LayoutChange, ...] = ()

    def stored(self) -> LayoutRecord:
        """The saved record, or the viewer's default when unset or unreadable."""
        value = self.read()
        fallback = self.default or layout.LayoutRecord(layout.Panel("conversation"))
        if value is None:
            return fallback
        try:
            return LayoutRecord.from_dict(value)
        except LayoutError:
            return fallback

    def current(self) -> LayoutRecord:
        return self.session if self.session is not None else self.stored()

    def run(self, text: str) -> str:
        try:
            changes = [parse(part) for part in text.split(";") if part.strip().strip(":")] or [parse(text)]
            if len(changes) > 1:
                changes = _as_one(changes)
        except CommandError as exc:
            return f"not a layout command: {exc}"
        return self.execute(*changes)

    def execute(self, *changes: LayoutChange) -> str:
        """All of them or none: one check, one redraw and one write for a sentence that says four things."""
        change = changes[0]
        if change.op == "reload":
            self.baseline, self.session, self.pending = self.read(), None, ()
            self.on_apply(None)
            return "layout reloaded from the saved setting"
        if change.op == "merge":
            if not self.pending:
                return "nothing to merge"
            pending, self.pending = self.pending, ()
            self.baseline, self.session = self.read(), None
            return self.execute(*pending)
        # NOT AN UNDO, which would take back what somebody else did, and say «layout restored» as if it had been one's own.
        if change.op != "undo" and self.session is None and self.drawn is not None and repr(now := self.read()) == self.drawn():
            # IT IS ON THE SCREEN ALREADY, whoever saved it, and the change is made on what is saved: nothing of theirs is lost.
            # Measured from this dashboard's own last change, a `collab layout` of the same person's agent, long since drawn, had
            # the next `:` line refused until a `:reload`. One that is not drawn yet is refused as ever: nobody has seen it.
            self.baseline = now
        if change.op == "undo":
            if self.session is not None:
                # THE LAST CHANGE WAS OF THIS SESSION ONLY, and saved nowhere: that one goes, and not the saved one under it as well.
                self.baseline, self.session, self.pending = self.read(), None, ()
                self.on_apply(None)
                return "the change for this session is taken back: this is the saved layout"
            rows = self.history.rows()
            if not rows:
                return "nothing to undo"
            was, left = rows[-1]
            if left != self.read():
                # SOMEBODY SAVED SINCE by a way that is not noted (`collab config`): going back would undo that too.
                return "nothing undone: the layout was changed since by something else than a layout command"
            return self._save(was, "", undo=True)
        try:
            new = self.session if (change.session and self.session is not None) else self.current()
            for one in changes:
                new = apply_change(new, one)
        except LayoutError as exc:
            return f"layout refused: {exc}"
        if change.session:
            self.session = new
            self.on_apply(new)
            return "layout applied for this session only – not saved"
        return self._save(new.to_dict(), change.backend, changes=changes)

    def _save(self, value: Any, backend: str, *, changes: tuple[LayoutChange, ...] = (),
              undo: bool = False) -> str:
        try:
            record = LayoutRecord.from_dict(value) if value is not None else None
        except LayoutError as exc:
            return f"layout refused: {exc}"
        now = self.read()
        if repr(now) != repr(self.baseline):
            # STALE: another terminal saved since this viewer read it. Writing
            # now would silently throw their change away.
            self.pending = changes
            return ("layout NOT applied: dashboard_layout changed in another terminal – "
                    "«:reload» takes theirs, «:merge» re-applies yours on top of it")
        self.session = record
        self.on_apply(record)                       # redraw first …
        try:
            self.write(value)                       # … then write …
        except (OSError, ValueError, TypeError) as exc:
            return f"layout applied, NOT saved: {exc}"
        # AS IT IS READ BACK, which the registry may have written otherwise: compared with what was handed to it, a layout
        # that somebody had written by hand was «changed in another terminal» as soon as it had been restored.
        value, rows = self.read(), self.history.rows()
        self.history.keep(rows[:-1] if undo else [*rows, [now, value]])
        self.baseline, self.session = value, None
        self.on_apply(None)
        where = {"tmux": "tmux", "ghostty": "Ghostty"}.get(backend, "every terminal")
        return f"layout {'restored' if undo else 'saved'} for {where}"   # … and only then say so
