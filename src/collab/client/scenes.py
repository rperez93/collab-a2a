"""Scenes: motion with a purpose, drawn from events the viewer may see, and nothing else.

Plan section 3, «Motion with a purpose», row D4.5 (built-in part). A scene is
DATA in a bounded declarative format: glyphs, connectors, markers and
suffixes for a fixed vocabulary of event kinds. It chooses how allowed events
are drawn; it can never choose what is shown, run anything, or put a control
character on the terminal.

Public surface
--------------

``parse_scene(data) -> Scene``
    Validate a scene record and build it; raises ``SceneError`` with the
    field and the reason. This is the seam for orchestrator-generated scenes
    (R3.6): whatever a reasoner proposes goes through here, then ``preview``,
    before it can be applied. A shared scene is parsed again by each receiver.

``BUILTINS`` / ``builtin(name)``
    ``team-map`` (messages moving between participants), ``task-flow`` (tasks
    moving between columns), ``quiet`` (text only).

``SceneEvent``
    One thing that happened, already in the viewer's terms: kind, source,
    target, state, a short label, the hub ``seq`` when the hub recorded it,
    and ``audience`` – the participant ids allowed to see it (None: everyone
    in the room).

``render(scene, events, width, height, *, viewer, tick=0, reduced=None,
monochrome=False, ascii_only=False) -> Frame``
    One frame: ``lines`` to draw, and ``text`` – one line carrying the same
    information, so the picture is never the only way to learn anything.
    ``tick`` is supplied by the caller's existing 4 Hz loop (``frame_tick``);
    there is no timer here.

``preview(scene, width=60, height=6)`` – a frame against ``SAMPLE_EVENTS``.

Rules every frame keeps
-----------------------

* an event whose ``audience`` excludes the viewer is not drawn and not in
  the text line – a direct message between two others is not even hinted at;
* a tick (``done``) or a cross (``failed``) is drawn only for an event the
  hub recorded (``seq``); until then it shows as awaiting;
* participant names and labels from events are neutralised with
  ``terminal_text.display_label`` – a name cannot carry an escape sequence;
* ``ascii_only`` maps every connector and marker to ASCII, for terminals and
  fonts without box drawing; ``monochrome`` drops tones;
* reduced motion (``watch_reduced_motion``) freezes markers in place.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

#: The bounds of the format, from the plan: 4 KiB, 32 nodes, 8 edge kinds,
#: 2 frames a second. Nothing past them is parsed.
MAX_BYTES = 4 * 1024
MAX_NODES = 32
MAX_EDGE_KINDS = 8
MAX_FPS = 2
#: A glyph, marker or suffix is a few columns: wide enough for «[=]» or
#: « ok», too narrow to smuggle a paragraph onto the screen.
MAX_GLYPH_COLUMNS = 6
MAX_STEPS = 32

#: What a scene may draw. It picks the look of these; it cannot add others.
NODE_KINDS = ("participant", "task")
EDGE_KINDS = ("message", "handoff", "review", "assign", "task_move", "goal", "decision", "file")
STATES = ("sent", "awaiting", "accepted", "done", "failed", "unknown")
#: The one label source a node may name. No expressions, no templates.
LABELS = ("name", "id")

#: One ASCII character for every non-ASCII one the built-ins use, so the
#: ASCII rendering keeps its shape column for column.
ASCII = {"─": "-", "═": "=", "│": "|", "▸": ">", "◂": "<", "●": "o", "○": "o", "✓": "v",
         "✗": "x", "→": ">", "←": "<", "…": ".", "·": ".", "▤": "#", "◆": "*", "⇢": ">"}


class SceneError(ValueError):
    """An invalid scene, with the field and the reason."""


def _printable(value: str, where: str) -> str:
    """No control, format or private-use character, ESC and C1 included.

    Category C covers C0 (ESC, BEL), C1 (the 8-bit CSI), bidi overrides (Cf)
    and unassigned code points: any of them can move the cursor, recolour or
    reorder a terminal line, which is how a «scene» would become a payload.
    """
    for char in value:
        if unicodedata.category(char).startswith("C"):
            raise SceneError(f"{where}: contains a control character U+{ord(char):04X}")
    return value


def _columns(value: str) -> int:
    from ..columns import width
    return width(value)


def _short(value: Any, where: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not value and not allow_empty):
        raise SceneError(f"{where}: must be a {'' if allow_empty else 'non-empty '}string")
    _printable(value, where)
    if _columns(value) > MAX_GLYPH_COLUMNS:
        raise SceneError(f"{where}: wider than {MAX_GLYPH_COLUMNS} columns")
    return value


def _exact(data: Any, keys: set[str], where: str, required: set[str] = frozenset()) -> Mapping:
    if not isinstance(data, Mapping):
        raise SceneError(f"{where}: must be an object")
    extra = set(data) - keys
    if extra:
        raise SceneError(f"{where}: unknown field {sorted(extra)[0]!r}")
    missing = set(required) - set(data)
    if missing:
        raise SceneError(f"{where}: needs {sorted(missing)[0]!r}")
    return data


def _int(value: Any, where: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise SceneError(f"{where}: must be a whole number from {low} to {high}")
    return value


@dataclass(frozen=True)
class NodeStyle:
    glyph: str
    label: str = "name"


@dataclass(frozen=True)
class EdgeStyle:
    path: str
    marker: str
    steps: int = 6


@dataclass(frozen=True)
class Scene:
    name: str
    scope: str = "local"
    min_cols: int = 40
    rows: int = 6
    nodes: Mapping[str, NodeStyle] = field(default_factory=dict)
    edges: Mapping[str, EdgeStyle] = field(default_factory=dict)
    suffixes: Mapping[str, str] = field(default_factory=dict)
    fps: int = 2
    #: How events are laid out: «map» (participants and edges), «flow» (task
    #: columns) or «text» (no picture). Built-ins choose; a custom scene is a map.
    form: str = "map"


def parse_scene(data: Any) -> Scene:
    """A validated custom scene, or SceneError naming the field."""
    if isinstance(data, (bytes, str)):
        raw = data.encode("utf-8") if isinstance(data, str) else data
        if len(raw) > MAX_BYTES:
            raise SceneError(f"scene: {len(raw)} bytes, over the {MAX_BYTES}-byte limit")
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise SceneError(f"scene: not JSON ({exc})") from exc
    try:
        size = len(json.dumps(data, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError, RecursionError) as exc:
        raise SceneError(f"scene: not plain JSON ({exc})") from exc
    if size > MAX_BYTES:
        raise SceneError(f"scene: {size} bytes, over the {MAX_BYTES}-byte limit")
    top = _exact(data, {"scene", "name", "scope", "size", "nodes", "edges", "states", "fps",
                        "monochrome_fallback"}, "scene", {"scene", "name"})
    if top["scene"] != 1 or type(top["scene"]) is not int:
        raise SceneError("scene: only format version 1 is understood")
    name = top["name"]
    if not isinstance(name, str) or re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", name) is None:
        raise SceneError("name: lower-case letters, digits and hyphens, at most 32")
    scope = top.get("scope", "local")
    if scope not in ("local", "shared"):
        raise SceneError("scope: «local» or «shared»")
    size = _exact(top.get("size", {}), {"min_cols", "rows"}, "size")
    min_cols = _int(size.get("min_cols", 40), "size.min_cols", 20, 240)
    rows = _int(size.get("rows", 6), "size.rows", 1, 12)
    nodes_raw = _exact(top.get("nodes", {}), set(NODE_KINDS), "nodes")
    if len(nodes_raw) > MAX_NODES:
        raise SceneError(f"nodes: more than {MAX_NODES}")
    nodes = {}
    for kind, spec in nodes_raw.items():
        spec = _exact(spec, {"glyph", "label"}, f"nodes.{kind}", {"glyph"})
        label = spec.get("label", "name")
        if label not in LABELS:
            raise SceneError(f"nodes.{kind}.label: one of {', '.join(LABELS)}; no expressions")
        nodes[kind] = NodeStyle(_short(spec["glyph"], f"nodes.{kind}.glyph"), label)
    edges_raw = top.get("edges", {})
    if isinstance(edges_raw, Mapping) and len(edges_raw) > MAX_EDGE_KINDS:
        raise SceneError(f"edges: more than {MAX_EDGE_KINDS} kinds")
    edges_raw = _exact(edges_raw, set(EDGE_KINDS), "edges")
    edges = {}
    for kind, spec in edges_raw.items():
        spec = _exact(spec, {"path", "marker", "steps"}, f"edges.{kind}", {"path", "marker"})
        path = _short(spec["path"], f"edges.{kind}.path")
        marker = _short(spec["marker"], f"edges.{kind}.marker")
        if _columns(path) != 1 or _columns(marker) != 1:
            raise SceneError(f"edges.{kind}: path and marker are one column each")
        edges[kind] = EdgeStyle(path, marker, _int(spec.get("steps", 6), f"edges.{kind}.steps", 1, MAX_STEPS))
    states_raw = _exact(top.get("states", {}), set(STATES), "states")
    suffixes = {}
    for state, spec in states_raw.items():
        spec = _exact(spec, {"suffix"}, f"states.{state}", {"suffix"})
        suffixes[state] = _short(spec["suffix"], f"states.{state}.suffix", allow_empty=True)
    fps = _int(top.get("fps", 2), "fps", 1, MAX_FPS)
    if top.get("monochrome_fallback", True) is not True:
        raise SceneError("monochrome_fallback: a scene must also render without colour")
    return Scene(name, scope, min_cols, rows, nodes, edges, suffixes, fps, "map")


# --- the built-ins --------------------------------------------------------------------

_DEFAULT_EDGES = {"message": EdgeStyle("─", "●", 6), "handoff": EdgeStyle("═", "●", 8),
                  "review": EdgeStyle("─", "●", 6), "assign": EdgeStyle("─", "◆", 6),
                  "task_move": EdgeStyle("─", "◆", 6), "goal": EdgeStyle("═", "◆", 8),
                  "decision": EdgeStyle("─", "●", 6), "file": EdgeStyle("─", "▤", 6)}
_DEFAULT_SUFFIXES = {"sent": "", "awaiting": " ?", "accepted": " …", "done": " ✓", "failed": " ✗",
                     "unknown": " ?"}

BUILTINS: dict[str, Scene] = {
    "team-map": Scene("team-map", nodes={"participant": NodeStyle("●"), "task": NodeStyle("◆", "id")},
                      edges=_DEFAULT_EDGES, suffixes=_DEFAULT_SUFFIXES, form="map"),
    "task-flow": Scene("task-flow", nodes={"task": NodeStyle("◆", "id")},
                       edges=_DEFAULT_EDGES, suffixes=_DEFAULT_SUFFIXES, form="flow"),
    "quiet": Scene("quiet", suffixes=_DEFAULT_SUFFIXES, form="text"),
}
DEFAULT = "team-map"


def builtin(name: str) -> Scene:
    try:
        return BUILTINS[name]
    except KeyError:
        raise SceneError(f"no built-in scene {name!r}; built-ins: {', '.join(BUILTINS)}") from None


# --- events and frames ------------------------------------------------------------------

@dataclass(frozen=True)
class SceneEvent:
    kind: str                       # one of EDGE_KINDS
    source: str                     # display name
    target: str = ""                # display name; for task_move, the column
    state: str = "sent"             # one of STATES
    label: str = ""                 # «T2 review requested»
    seq: int | None = None          # the hub's sequence number, once recorded
    audience: tuple[str, ...] | None = None   # participant ids; None = the room
    started: int = 0                # the tick the event appeared at


@dataclass(frozen=True)
class Frame:
    lines: tuple[str, ...]
    text: str
    #: One tone per line («accent», «dim», «good», «bad», «text»); all «text» in monochrome.
    tones: tuple[str, ...] = ()


#: Task columns for task-flow, left to right.
FLOW_COLUMNS = ("open", "claimed", "review", "done")

SAMPLE_EVENTS = (
    SceneEvent("review", "claude-1", "friday", "sent", "T2 review requested", seq=None, started=0),
    SceneEvent("review", "claude-1", "friday", "awaiting", "T2 review offered, pending", seq=41, started=0),
    SceneEvent("review", "friday", "claude-1", "done", "T2 reviewed 7bd3, passed", seq=42, started=0),
)


def frame_tick(now: float, fps: int, started: float = 0.0) -> int:
    """The frame number for ``now``: computed by the caller's loop, never a timer."""
    return max(0, int((now - started) * max(1, min(fps, MAX_FPS))))


def reduced_motion() -> bool:
    from ..runtime_settings import get
    return bool(get("watch_reduced_motion"))


def _visible(events: Iterable[SceneEvent], viewer: str) -> list[SceneEvent]:
    """Only what the viewer may see. Not drawn, not counted, not described."""
    return [e for e in events if e.audience is None or viewer in e.audience]


def _state(event: SceneEvent) -> str:
    """A result is shown only once the hub has recorded it."""
    state = event.state if event.state in STATES else "unknown"
    if state in ("done", "failed", "accepted") and event.seq is None:
        return "awaiting"
    return state


def _clean(value: str) -> str:
    from ..terminal_text import display_label
    return display_label(value)


def _fit(text: str, width: int) -> str:
    from ..columns import clip
    return clip(text, max(width, 0))


def _ascii(text: str) -> str:
    return "".join(ASCII.get(c, c) if ord(c) >= 128 else c for c in text).encode(
        "ascii", "replace").decode("ascii")


def _edge_line(scene: Scene, event: SceneEvent, width: int, tick: int, reduced: bool) -> str:
    style = scene.edges.get(event.kind) or _DEFAULT_EDGES.get(event.kind) or EdgeStyle("─", "●")
    state = _state(event)
    source, target = _clean(event.source), _clean(event.target)
    suffix = scene.suffixes.get(state, "")
    span = max(width - _columns(source) - _columns(target) - _columns(suffix) - 4, 3)
    if state == "sent":
        # In transit: the marker moves along the path, one step per frame,
        # and stops before the arrowhead – arriving is the hub's to say.
        position = 0 if reduced else min((tick - event.started) % (style.steps + 1), style.steps)
        at = min(span - 2, int(position * (span - 2) / max(style.steps, 1)))
        body = style.path * at + style.marker + style.path * (span - at - 2) + "▸"
        return f"{source} {body} {target}{suffix}"
    if state == "done" and event.seq is not None:
        # The answer travels back: drawn from the one it returns to, with the
        # arrowhead at their end – «claude-1 ◂──── ✓ friday» in the plan.
        return f"{target} {'◂' + style.path * (span - 1)}{suffix} {source}"
    return f"{source} {style.path * (span - 1) + '▸'}{suffix} {target}"


def _describe(event: SceneEvent) -> str:
    state = _state(event)
    words = {"sent": "in transit", "awaiting": "awaiting the hub or the recipient", "accepted": "accepted",
             "done": f"recorded #{event.seq}", "failed": f"failed, recorded #{event.seq}",
             "unknown": "state unknown"}[state]
    target = f" → {_clean(event.target)}" if event.target else ""
    label = f": {_clean(event.label)}" if event.label else ""
    return f"{_clean(event.source)}{target}{label} ({event.kind}, {words})"


def render(scene: Scene, events: Iterable[SceneEvent], width: int, height: int, *, viewer: str,
           tick: int = 0, reduced: bool | None = None, monochrome: bool = False,
           ascii_only: bool = False) -> Frame:
    """One frame of ``scene`` for the events the viewer may see."""
    reduced = reduced_motion() if reduced is None else reduced
    shown = _visible(events, viewer)
    # The newest that fit. MAX_NODES bounds the participants a map can name.
    rows = max(0, min(height, scene.rows))
    # Newest first: when the line is clipped, what is lost is the oldest.
    text = "; ".join(_describe(e) for e in reversed(shown[-max(rows, 1):])) or "nothing happening"
    lines: list[str] = []
    tones: list[str] = []
    if scene.form == "map" and rows:
        # Task moves are the board's (task-flow); on the map they would turn
        # a task id and a column name into «participants».
        shown_map = [e for e in shown if e.kind != "task_move"]
        people = []
        for e in shown_map:
            for name in (e.source, e.target):
                if name and name not in people and len(people) < MAX_NODES:
                    people.append(name)
        glyph = scene.nodes.get("participant", NodeStyle("●")).glyph
        lines.append(" ".join(f"{glyph}{_clean(p)}" for p in people) or "(no one)")
        tones.append("accent")
        for event in shown_map[-(rows - 1):] if rows > 1 else []:
            lines.append(_edge_line(scene, event, width, tick, reduced))
            tones.append({"done": "good", "failed": "bad", "sent": "dim"}.get(_state(event), "text"))
    elif scene.form == "flow" and rows:
        column = max(width // len(FLOW_COLUMNS), 6)
        lines.append("".join(_fit(c.upper(), column - 1).ljust(column) for c in FLOW_COLUMNS))
        tones.append("accent")
        cells: dict[str, list[str]] = {c: [] for c in FLOW_COLUMNS}
        for e in shown:
            if e.kind == "task_move" and e.target in cells:
                mark = scene.nodes.get("task", NodeStyle("◆", "id")).glyph
                moving = e.state == "sent" and not reduced and (tick - e.started) % 2 == 0
                cells[e.target].append(f"{'⇢' if moving else mark}{_clean(e.label or e.source)}")
        for i in range(rows - 1):
            row = "".join(_fit(cells[c][i] if i < len(cells[c]) else "", column - 1).ljust(column)
                          for c in FLOW_COLUMNS)
            if row.strip():
                lines.append(row)
                tones.append("text")
    out = [_fit(line, width) for line in lines[:rows]]
    text = _fit(text, max(width, 20) * 3)
    if ascii_only:
        out, text = [_ascii(line) for line in out], _ascii(text)
    if monochrome:
        tones = ["text"] * len(out)
    return Frame(tuple(out), text, tuple(tones[:len(out)]))


def preview(scene: Scene, width: int = 60, height: int = 6, **kwargs) -> Frame:
    """The scene against sample events, before anyone applies it (`:preview`)."""
    return render(scene, SAMPLE_EVENTS, width, height, viewer="claude-1", **kwargs)
