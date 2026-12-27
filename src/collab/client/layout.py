"""The dashboard's arrangement as a typed tree: validated, and never rewritten by a resize.

Plan section 3, «Changing the layout by talking», and row D4.1. A layout is
a tree of splits whose leaves are panels. It reaches the dashboard from three
places – the settings file, an orchestrator's typed change (D4.4), a remote
proposal – and from all three it is DATA to be checked, never instructions:
an invalid record is refused with a reason a person can act on, and the
dashboard keeps what it had.

Public surface
--------------

``Panel(name)`` and ``Split(direction, sizes, children)``
    The two node types. ``direction`` is ``rows`` (children stacked) or
    ``columns`` (side by side); ``sizes`` are positive integer proportions
    summing to 100, one per child.

``LayoutRecord(default, hidden=(), pinned=("needs_you",), tmux=None, ghostty=None)``
    The ``dashboard_layout`` setting. ``tree_for(backend)`` picks the tmux
    or Ghostty tree when one is set, else ``default``. ``to_dict()`` and
    ``LayoutRecord.from_dict(data)`` round-trip the JSON form shown in the
    plan; ``from_dict`` raises ``LayoutError`` with the path and the reason.

``parse_node(data) -> Node`` – one tree, validated the same way.

``arrange(tree, width, height, *, minimums=MINIMUMS) -> Arrangement``
    Integer rectangles for the panels on a screen of this size. Proportions
    are honoured exactly where they fit; where they do not, the display is
    ADAPTED – minimums raised, then the smallest-share children dropped – and
    ``Arrangement.adapted`` says so. Pure: it reads the tree and returns
    rectangles. Nothing here writes, so a small terminal can never shrink the
    saved proportions.

``from_watch(settings) -> LayoutRecord``
    The record today's ``watch_layout`` / ``watch_roster_size`` describe, so
    an older configuration is read as the initial layout and keeps working.

``load(config) -> Loaded``
    The record in effect for a configuration mapping: ``dashboard_layout``
    when it is present and valid, otherwise the migrated watch settings – and
    when the stored record is invalid, ``Loaded.problem`` carries the reason
    instead of the viewer failing.

``two_pane(tree) -> tuple[str | None, float | None]``
    What the current two-pane viewer can show of a tree: its view (``both``,
    ``chat``, ``roster``) and the team panel's share when both are placed;
    (None, None) for a shape it cannot draw, so the watch settings still apply.

Validation rules (each failure names the node path)
---------------------------------------------------

* panel names are known (``PANELS``), or name a script of the person's own (``my:NAME``,
  ``script_panels``) – whether there is such a file is asked when it is drawn, so that a
  file that is gone costs its panel and not the layout; a node is exactly a panel or a split;
* a split has 2–``MAX_CHILDREN`` children and one positive integer size per
  child, and the sizes sum to 100;
* no panel is placed twice, anywhere in the tree;
* a hidden panel is not placed; a pinned panel is not placed (it lives
  outside the tree) and only ``PINNABLE`` panels may be pinned;
* «needs_you» is always pinned: it can be neither unpinned nor hidden;
* depth is at most ``MAX_DEPTH`` and the JSON form at most ``MAX_RECORD_BYTES``.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Mapping, Union

#: Every panel the dashboard knows. A later version may add more; an older
#: one refuses a record naming a panel it cannot draw rather than drawing a
#: hole where it should be.
PANELS = ("team", "conversation", "tasks", "goal", "timeline", "health",
          "scene", "since_you_left", "needs_you")
#: Panels that live outside the tree, always on screen. «Needs you» is the
#: one thing a layout must never be able to hide by accident.
PINNABLE = ("needs_you",)
DIRECTIONS = ("rows", "columns")
#: Splits per level. Six side by side at 80 columns is already 13 columns
#: each; more is a layout nobody can read, or a generated one gone wrong.
MAX_CHILDREN = 6
#: Nesting. Four levels express every arrangement in the plan with room to
#: spare, and bound the work a hostile record can ask of the validator.
MAX_DEPTH = 4
#: Which panel survives when a screen cannot hold them all: earlier is kept
#: longer. The conversation last of all – the viewer's own rule under eight
#: rows is «show the conversation rather than squeeze both» – then the team,
#: the work, and the decoration first.
KEEP_ORDER = ("conversation", "team", "tasks", "goal", "since_you_left", "timeline",
              "health", "scene", "needs_you")
#: The whole record as JSON. The plan's example is under 400 bytes.
MAX_RECORD_BYTES = 8 * 1024
#: The smallest (columns, rows) each panel is useful at. Set against the 80×24
#: dashboard in plan section 3: the conversation needs a line of text and its
#: header, the team panel one card row, a timeline a line of events.
MINIMUMS: dict[str, tuple[int, int]] = {
    "team": (20, 3), "conversation": (30, 4), "tasks": (24, 3), "goal": (24, 3),
    "timeline": (30, 3), "health": (20, 2), "scene": (16, 3),
    "since_you_left": (24, 3), "needs_you": (20, 1),
}


#: The same for a panel that is somebody's own script: a line of text and its heading.
OWN_MINIMUM = (16, 2)


def known(name: Any) -> bool:
    from .script_panels import is_script
    return name in PANELS if not isinstance(name, str) or ":" not in name else is_script(name)


def _least(name: str, minimums: Mapping[str, tuple[int, int]]) -> tuple[int, int]:
    return minimums.get(name, OWN_MINIMUM if ":" in name else (1, 1))


def _rank(name: str) -> int:
    """Earlier is kept longer. A panel that somebody made for themselves, before the decoration."""
    return KEEP_ORDER.index(name) if name in KEEP_ORDER else KEEP_ORDER.index("scene") if ":" in name else len(KEEP_ORDER)


class LayoutError(ValueError):
    """An invalid layout, with the path of the node and the reason."""


@dataclass(frozen=True)
class Panel:
    name: str

    def to_dict(self) -> dict:
        return {"panel": self.name}


@dataclass(frozen=True)
class Split:
    direction: str
    sizes: tuple[int, ...]
    children: tuple["Node", ...]

    def to_dict(self) -> dict:
        return {"split": self.direction, "sizes": list(self.sizes),
                "children": [child.to_dict() for child in self.children]}


Node = Union[Panel, Split]


def panels_in(node: Node) -> list[str]:
    """Placed panels, left to right and top to bottom."""
    if isinstance(node, Panel):
        return [node.name]
    return [name for child in node.children for name in panels_in(child)]


def without(node: Node, name: str) -> Node | None:
    """`node` with the panel `name` taken out of it, its room given to those beside it; None where nothing is left."""
    if isinstance(node, Panel):
        return None if node.name == name else node
    left = [(child, size) for one, size in zip(node.children, node.sizes) if (child := without(one, name)) is not None]
    if len(left) < 2:
        return left[0][0] if left else None
    return Split(node.direction, tuple(size for _, size in left), tuple(child for child, _ in left))


def parse_node(data: Any, path: str = "layout", depth: int = 0) -> Node:
    """One validated tree. Raises LayoutError naming ``path``."""
    if depth > MAX_DEPTH:
        raise LayoutError(f"{path}: nested deeper than {MAX_DEPTH} levels")
    if not isinstance(data, Mapping):
        raise LayoutError(f"{path}: must be an object with «panel» or «split»")
    keys = set(data)
    if "panel" in keys:
        if keys != {"panel"}:
            raise LayoutError(f"{path}: a panel takes only «panel», not {sorted(keys - {'panel'})}")
        name = data["panel"]
        if not known(name):
            raise LayoutError(f"{path}: unknown panel {name!r}; known: {', '.join(PANELS)}, or my:NAME for one of your own")
        return Panel(name)
    if keys != {"split", "sizes", "children"}:
        raise LayoutError(f"{path}: a split takes exactly «split», «sizes» and «children»")
    direction, sizes, children = data["split"], data["sizes"], data["children"]
    if direction not in DIRECTIONS:
        raise LayoutError(f"{path}: split must be «rows» or «columns», not {direction!r}")
    if not isinstance(children, list) or not 2 <= len(children) <= MAX_CHILDREN:
        raise LayoutError(f"{path}: a split needs 2 to {MAX_CHILDREN} children")
    if (not isinstance(sizes, list) or len(sizes) != len(children)
            or not all(type(s) is int for s in sizes)):
        raise LayoutError(f"{path}: needs one whole-number size per child ({len(children)})")
    if any(s <= 0 for s in sizes):
        raise LayoutError(f"{path}: sizes must be positive, got {sizes}")
    if sum(sizes) != 100:
        raise LayoutError(f"{path}: sizes sum to {sum(sizes)}, not 100")
    parsed = tuple(parse_node(child, f"{path}.children[{i}]", depth + 1)
                   for i, child in enumerate(children))
    return Split(direction, tuple(sizes), parsed)


def _names(value: Any, field: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise LayoutError(f"{field}: must be a list of panel names")
    unknown = [v for v in value if not known(v)]
    if unknown:
        raise LayoutError(f"{field}: unknown panel {unknown[0]!r}")
    if len(set(value)) != len(value):
        raise LayoutError(f"{field}: names a panel twice")
    return tuple(value)


@dataclass(frozen=True)
class LayoutRecord:
    default: Node
    hidden: tuple[str, ...] = ()
    pinned: tuple[str, ...] = ("needs_you",)
    tmux: Node | None = None
    ghostty: Node | None = None

    def tree_for(self, backend: str | None = None) -> Node:
        """The tree for this terminal: its own entry when set, else the default."""
        chosen = {"tmux": self.tmux, "ghostty": self.ghostty}.get(backend or "")
        return chosen if chosen is not None else self.default

    def to_dict(self) -> dict:
        return {"default": self.default.to_dict(), "hidden": list(self.hidden),
                "pinned": list(self.pinned),
                "tmux": self.tmux.to_dict() if self.tmux is not None else None,
                "ghostty": self.ghostty.to_dict() if self.ghostty is not None else None}

    @classmethod
    def from_dict(cls, data: Any) -> "LayoutRecord":
        """Validate and build. Unknown top-level keys are dropped, as
        HubConfig.load does, so a record a newer collab wrote stays readable;
        anything wrong inside a tree is refused, with its path."""
        if not isinstance(data, Mapping):
            raise LayoutError("dashboard_layout: must be an object")
        try:
            size = len(json.dumps(data))
        except RecursionError as exc:
            raise LayoutError("dashboard_layout: nested too deeply to be a layout") from exc
        except (TypeError, ValueError) as exc:
            raise LayoutError(f"dashboard_layout: not plain JSON ({exc})") from exc
        if size > MAX_RECORD_BYTES:
            raise LayoutError(f"dashboard_layout: {size} bytes, over the {MAX_RECORD_BYTES}-byte limit")
        if "default" not in data:
            raise LayoutError("dashboard_layout: needs a «default» tree")
        hidden = _names(data.get("hidden"), "hidden")
        pinned = _names(data.get("pinned", ["needs_you"]), "pinned")
        # «Needs you» is pinned outside the tree (plan section 3). A record
        # that unpins or hides it would let a layout – or an orchestrator
        # writing one – hide the one panel that asks the person for something.
        if "needs_you" not in pinned:
            raise LayoutError("pinned: «needs_you» must stay pinned; a layout cannot hide it")
        if "needs_you" in hidden:
            raise LayoutError("hidden: «needs_you» cannot be hidden")
        for name in pinned:
            if name not in PINNABLE:
                raise LayoutError(f"pinned: {name!r} cannot be pinned; only {', '.join(PINNABLE)}")
        if set(hidden) & set(pinned):
            raise LayoutError(f"pinned: {sorted(set(hidden) & set(pinned))[0]!r} is also hidden")
        trees = {}
        for key in ("default", "tmux", "ghostty"):
            raw = data.get(key)
            if raw is None:
                trees[key] = None
                continue
            tree = parse_node(raw, key)
            placed = panels_in(tree)
            twice = sorted({n for n in placed if placed.count(n) > 1})
            if twice:
                raise LayoutError(f"{key}: panel {twice[0]!r} is placed more than once")
            for name in placed:
                if name in hidden:
                    raise LayoutError(f"{key}: panel {name!r} is placed and also hidden")
                if name in pinned:
                    raise LayoutError(f"{key}: panel {name!r} is pinned, so it lives outside the tree")
            trees[key] = tree
        return cls(trees["default"], hidden, pinned, trees["tmux"], trees["ghostty"])


# --- putting it on a screen ------------------------------------------------------

@dataclass(frozen=True)
class Placement:
    panel: str
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class Arrangement:
    placements: tuple[Placement, ...]
    #: Panels the screen could not hold, smallest share first.
    dropped: tuple[str, ...]
    #: True when anything differs from the saved proportions: a minimum was
    #: raised, a panel dropped, or a panel drawn below its minimum.
    adapted: bool


def _apportion(total: int, weights: list[int]) -> list[int]:
    """Split ``total`` cells in proportion to ``weights``, exactly, by largest remainder."""
    whole = sum(weights)
    if whole <= 0 or total <= 0:
        return [0] * len(weights)
    exact = [total * w / whole for w in weights]
    cells = [int(e) for e in exact]
    order = sorted(range(len(weights)), key=lambda i: (cells[i] - exact[i], i))
    for i in order[:total - sum(cells)]:
        cells[i] += 1
    return cells


def _minimum(node: Node, axis: int, minimums) -> int:
    """The least extent along ``axis`` (0 columns, 1 rows) this subtree needs."""
    if isinstance(node, Panel):
        return _least(node.name, minimums)[axis]
    along = (node.direction == "columns") == (axis == 0)
    parts = [_minimum(child, axis, minimums) for child in node.children]
    return sum(parts) if along else max(parts)


def arrange(tree: Node, width: int, height: int, *,
            minimums: Mapping[str, tuple[int, int]] = MINIMUMS) -> Arrangement:
    """Rectangles for ``tree`` on a ``width`` × ``height`` screen. Pure."""
    placements: list[Placement] = []
    dropped: list[str] = []
    adapted = [False]

    def place(node: Node, x: int, y: int, w: int, h: int) -> None:
        if isinstance(node, Panel):
            need_w, need_h = _least(node.name, minimums)
            if w < need_w or h < need_h:
                adapted[0] = True
            placements.append(Placement(node.name, x, y, w, h))
            return
        axis = 0 if node.direction == "columns" else 1
        total = w if axis == 0 else h
        live = list(range(len(node.children)))
        mins = [_minimum(child, axis, minimums) for child in node.children]
        # Too small for every child even at its minimum: drop children until
        # the rest fit, or one is left – the least important first (by the
        # most important panel each holds, KEEP_ORDER), then the smallest share.
        def keep(i: int) -> int:
            return min(_rank(n) for n in panels_in(node.children[i]))
        while len(live) > 1 and sum(mins[i] for i in live) > total:
            smallest = max(live, key=lambda i: (keep(i), -node.sizes[i], i))
            live.remove(smallest)
            dropped.extend(panels_in(node.children[smallest]))
            adapted[0] = True
        cells = dict(zip(live, _apportion(total, [node.sizes[i] for i in live])))
        # Raise anyone below their minimum, taking the cells from the others
        # in proportion to what they have above theirs. Bounded: each pass
        # fixes at least one child at its minimum.
        fixed: set[int] = set()
        for _ in range(len(live)):
            short = [i for i in live if i not in fixed and cells[i] < mins[i]]
            if not short or sum(mins[i] for i in live) > total:
                break
            adapted[0] = True
            for i in short:
                fixed.add(i)
                cells[i] = mins[i]
            rest = [i for i in live if i not in fixed]
            left = total - sum(cells[i] for i in fixed)
            for i, c in zip(rest, _apportion(left, [node.sizes[i] for i in rest])):
                cells[i] = c
        offset = 0
        for i in live:
            extent = cells[i]
            if axis == 0:
                place(node.children[i], x + offset, y, extent, h)
            else:
                place(node.children[i], x, y + offset, w, extent)
            offset += extent

    place(tree, 0, 0, max(width, 0), max(height, 0))
    return Arrangement(tuple(placements), tuple(dropped), adapted[0])


# --- where a record comes from -------------------------------------------------------

def from_watch(settings: Mapping[str, Any]) -> LayoutRecord:
    """The record the pre-dashboard settings describe (plan M4, «Older clients»).

    ``watch_layout`` chat and roster are one panel each; split and tmux are
    the team panel above the conversation at ``watch_roster_size`` percent.
    """
    view = str(settings.get("layout") or "split")
    if view == "chat":
        return LayoutRecord(Panel("conversation"), hidden=("team",))
    if view == "roster":
        return LayoutRecord(Panel("team"), hidden=("conversation",))
    try:
        share = int(settings.get("roster_size") or 30)
    except (TypeError, ValueError):
        share = 30
    share = max(5, min(share, 90))
    position = str(settings.get("roster_position") or "top")
    direction = "columns" if position in ("left", "right") else "rows"
    if position in ("bottom", "right"):
        return LayoutRecord(Split(direction, (100 - share, share), (Panel("conversation"), Panel("team"))))
    return LayoutRecord(Split(direction, (share, 100 - share), (Panel("team"), Panel("conversation"))))


@dataclass(frozen=True)
class Loaded:
    record: LayoutRecord
    #: ``dashboard_layout`` or ``watch settings``.
    source: str
    #: Why a stored ``dashboard_layout`` was not used, or "".
    problem: str = ""


def load(config: Mapping[str, Any], watch: Mapping[str, Any] | None = None) -> Loaded:
    """The layout in effect. An invalid stored record is reported, not fatal."""
    if watch is None:
        from ..config import watch_settings
        watch = watch_settings()
    stored = config.get("dashboard_layout") if isinstance(config, Mapping) else None
    if stored is None:
        return Loaded(from_watch(watch), "watch settings")
    try:
        return Loaded(LayoutRecord.from_dict(stored), "dashboard_layout")
    except LayoutError as exc:
        return Loaded(from_watch(watch), "watch settings", f"dashboard_layout ignored: {exc}")


def two_pane(tree: Node) -> tuple[str | None, float | None]:
    """The current viewer's reading of a tree: which view, and the team's share.

    The two-pane viewer draws the team ABOVE the conversation, or one of them
    alone. Only those three shapes are readable: a lone conversation
    (``chat``), a lone team (``roster``), and a rows split of exactly team
    then conversation (``both`` at the team's share). Anything else –
    reversed, side by side, or a richer dashboard tree – is (None, None): the
    viewer keeps following the watch settings rather than drawing something
    the tree did not say. The full tree is the dashboard's (D4.2).
    """
    if isinstance(tree, Panel):
        return {"conversation": ("chat", None), "team": ("roster", None)}.get(tree.name, (None, None))
    if (tree.direction == "rows" and len(tree.children) == 2
            and tree.children[0] == Panel("team") and tree.children[1] == Panel("conversation")):
        return "both", tree.sizes[0] / 100
    return None, None
