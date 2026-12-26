"""Scenes of the person's own, or of their agent's making: `scenes/NAME.json` beside config.json (D4.5).

A SCENE IS DATA and stays data: `scenes.parse_scene` bounds it (4 KiB, 32 nodes, 8 edges, closed vocabulary), and nothing
in it runs, names an event to show, or reaches the terminal unchecked. It is drawn in ASCII alone. A character that is
neither ASCII nor one that the renderer has an ASCII form for («─» for «-») is refused, so that what the file says and
what is drawn are the same thing.

CHECKED AT EVERY LOAD, and whose file it is at every frame that draws it: `collab scene check` a week ago says nothing
of the file as it is now. One that is not good any more costs its picture, which is then the built-in, and says so.

Which is drawn is the setting `dashboard_scene`, that `collab scene use NAME` writes once the file is good.
"""
from __future__ import annotations

from typing import Any

from . import scenes
from .script_panels import PanelError, find, names

KIND = "scenes"
_READ: dict[str, Any] = {}


def load(name: str) -> scenes.Scene:
    """The scene of that name, built-in or from its file. Raises SceneError with the reason."""
    if name in scenes.BUILTINS:
        return scenes.BUILTINS[name]
    try:
        path = find(name, KIND)
        found = path.stat()
        key = (str(path), found.st_mtime_ns, found.st_size, found.st_ino)
        if _READ.get("key") != key:
            if path.suffix != ".json":
                raise scenes.SceneError(f"{path.name}: a scene is a .json file")
            with path.open("rb") as fh:
                scene = scenes.parse_scene(fh.read(scenes.MAX_BYTES + 1))
            _plain(scene)
            _READ.clear()
            _READ.update(key=key, scene=scene)
        return _READ["scene"]
    except PanelError as exc:
        raise scenes.SceneError(str(exc)) from exc
    except OSError as exc:
        raise scenes.SceneError(f"it cannot be read ({type(exc).__name__})") from exc


def _plain(scene: scenes.Scene) -> None:
    said = {**{f"nodes.{k}.glyph": n.glyph for k, n in scene.nodes.items()},
            **{f"edges.{k}.path": e.path for k, e in scene.edges.items()},
            **{f"edges.{k}.marker": e.marker for k, e in scene.edges.items()},
            **{f"states.{k}.suffix": s for k, s in scene.suffixes.items()}}
    for where, text in said.items():
        # A field that was left out has the built-ins' own characters, each of which has its ASCII form.
        bad = sorted({c for c in text if ord(c) >= 128 and c not in scenes.ASCII})
        if bad:
            raise scenes.SceneError(f"{where}: {bad[0]!r} has no ASCII form, and a scene is drawn in ASCII")


def chosen() -> str:
    """`dashboard_scene`; a build whose settings have none draws the built-in."""
    from ..runtime_settings import get
    try:
        return str(get("dashboard_scene") or scenes.DEFAULT)
    except (KeyError, ValueError):
        return scenes.DEFAULT


def every() -> list[str]:
    return [*scenes.BUILTINS, *(n for n in names(KIND) if n not in scenes.BUILTINS)]


__all__ = ["KIND", "chosen", "every", "load"]
