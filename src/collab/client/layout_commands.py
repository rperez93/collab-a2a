"""Changing the dashboard layout with typed commands – and never calling it saved early.

Plan section 3, «Changing the layout by talking», row D4.4 (mechanics). The
words a person types on the dashboard's ``:`` line are parsed into a TYPED
``LayoutChange``; natural language arrives later through the reasoner (R3.6),
which produces the same ``LayoutChange`` and calls the same ``execute``.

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
    undo                         the previous saved layout (ten steps, this viewer)
    reload | merge               after a stale-edit refusal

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

OPS = ("place", "move", "resize", "stack", "hide", "restore", "undo", "reload", "merge")
SIDES = ("left", "right", "above", "below")
#: Saved layouts this viewer can go back to.
HISTORY = 10
USAGE = ("place|move <panel> left|right|above|below <target> [n%] · resize <panel> n% · "
         "stack <panel> under <target> · hide <panel> · restore <panel> · undo · "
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
    if not words or words[0] not in OPS:
        raise CommandError(f"unknown layout command; {USAGE}")
    op, rest = words[0], words[1:]

    def size(word: str) -> int:
        match = re.fullmatch(r"([0-9]{1,2})%?", word)
        if match is None or not 1 <= int(match.group(1)) <= 99:
            raise CommandError(f"a size is a percentage from 1 to 99, not {word!r}")
        return int(match.group(1))

    def panel(word: str) -> str:
        if word not in layout.PANELS:
            raise CommandError(f"unknown panel {word!r}; panels: {', '.join(layout.PANELS)}")
        return word

    try:
        if op in ("undo", "reload", "merge"):
            if rest:
                raise CommandError(f"{op} takes nothing more")
            return LayoutChange(op, backend=backend, session=session)
        if op in ("place", "move") or (op == "restore" and len(rest) > 1):
            if len(rest) not in (3, 4) or rest[1] not in SIDES:
                raise CommandError(f"{op} <panel> left|right|above|below <target> [n%]")
            return LayoutChange(op, panel(rest[0]), rest[1], panel(rest[2]),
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
    if op in ("place", "move", "restore", "stack") and change.target and change.target not in placed:
        raise LayoutError(f"{change.target} is not on screen to place {name} beside")
    if op == "place" and name in placed:
        raise LayoutError(f"{name} is already placed; use «move {name} …»")
    if op in ("move", "resize", "hide") and name not in placed:
        raise LayoutError(f"{name} is not placed" + ("; use «restore»" if name in hidden else ""))
    if op == "restore" and (name in placed or (name not in hidden and not change.backend)):
        raise LayoutError(f"{name} is not hidden")
    if op in ("move", "hide"):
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


class Commands:
    """One viewer's layout commands: its baseline, its session override, its undo."""

    def __init__(self, *, read: Callable[[], Any] = _read_stored,
                 write: Callable[[Any], None] = _write_stored,
                 default: LayoutRecord | None = None,
                 on_apply: Callable[[LayoutRecord | None], None] | None = None) -> None:
        self.read, self.write, self.on_apply = read, write, on_apply or (lambda record: None)
        self.default = default
        self.baseline = self.read()
        self.session: LayoutRecord | None = None
        self.history: list[Any] = []
        self.pending: LayoutChange | None = None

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
            change = parse(text)
        except CommandError as exc:
            return f"not a layout command: {exc}"
        return self.execute(change)

    def execute(self, change: LayoutChange) -> str:
        """The seam the reasoner (R3.6) calls with a typed change."""
        if change.op == "reload":
            self.baseline, self.session, self.pending = self.read(), None, None
            self.on_apply(None)
            return "layout reloaded from the saved setting"
        if change.op == "merge":
            if self.pending is None:
                return "nothing to merge"
            pending, self.pending = self.pending, None
            self.baseline, self.session = self.read(), None
            return self.execute(pending)
        if change.op == "undo":
            if not self.history:
                return "nothing to undo"
            previous = self.history[-1]
            return self._save(previous, "", undo=True)
        try:
            base = self.session if (change.session and self.session is not None) else self.current()
            new = apply_change(base, change)
        except LayoutError as exc:
            return f"layout refused: {exc}"
        if change.session:
            self.session = new
            self.on_apply(new)
            return "layout applied for this session only – not saved"
        return self._save(new.to_dict(), change.backend, change=change)

    def _save(self, value: Any, backend: str, *, change: LayoutChange | None = None,
              undo: bool = False) -> str:
        try:
            record = LayoutRecord.from_dict(value) if value is not None else None
        except LayoutError as exc:
            return f"layout refused: {exc}"
        now = self.read()
        if repr(now) != repr(self.baseline):
            # STALE: another terminal saved since this viewer read it. Writing
            # now would silently throw their change away.
            self.pending = change
            return ("layout NOT applied: dashboard_layout changed in another terminal – "
                    "«:reload» takes theirs, «:merge» re-applies yours on top of it")
        self.session = record
        self.on_apply(record)                       # redraw first …
        try:
            self.write(value)                       # … then write …
        except (OSError, ValueError, TypeError) as exc:
            return f"layout applied, NOT saved: {exc}"
        if undo:
            self.history.pop()
        else:
            self.history = (self.history + [now])[-HISTORY:]
        self.baseline, self.session = value, None
        self.on_apply(None)
        where = {"tmux": "tmux", "ghostty": "Ghostty"}.get(backend, "every terminal")
        return f"layout {'restored' if undo else 'saved'} for {where}"   # … and only then say so
