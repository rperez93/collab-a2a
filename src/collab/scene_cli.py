"""`collab scene`: the picture in the dashboard's SCENE panel (D4.5).

    collab scene list                 what there is, and which is drawn
    collab scene check NAME           is `scenes/NAME.json` a scene, or why not
    collab scene preview NAME         one frame of it against made-up events
    collab scene use NAME             draw it from now on; refused where `check` would refuse

An agent asked for a scene writes the file, runs `check` and `preview`, and then `use`. A name may be a built-in's.
"""
from __future__ import annotations

import json
from typing import Any


def add_parser(sub: Any, func: Any) -> None:
    p = sub.add_parser("scene", help="choose the picture in the dashboard's SCENE panel, a built-in or one from a file of your own")
    what = p.add_subparsers(dest="scene_action", required=True, metavar="ACTION")
    listed = what.add_parser("list", help="the scenes there are, and which one is drawn")
    listed.add_argument("--json", action="store_true", help="print it as JSON")
    for name, text in (("check", "say whether a scene file is good, or why not"),
                       ("preview", "print one frame of it against made-up events"),
                       ("use", "draw it from now on, if it is good")):
        one = what.add_parser(name, help=text)
        one.add_argument("name", metavar="NAME", help="a built-in, or the name of a file in `scenes/` beside config.json, without .json")
    p.set_defaults(func=func)


def run(args: Any) -> int:
    from .cli import dim, fail, ok
    from .client import scene_files, scenes
    from .client.script_panels import folder
    if args.scene_action == "list":
        now, there = scene_files.chosen(), scene_files.every()
        if args.json:
            print(json.dumps({"folder": str(folder(scene_files.KIND)), "drawn": now, "scenes": there}))
            return 0
        for name in there:
            print(f"  {'●' if name == now else ' '} {name}" + ("" if name in scenes.BUILTINS else dim("  yours")))
        print(dim(f"  your own go in {folder(scene_files.KIND)}"))
        return 0
    try:
        scene = scene_files.load(args.name)
    except scenes.SceneError as exc:
        fail(f"{args.name} is not used: {exc}" if args.scene_action == "use" else f"{args.name}: {exc}")
        return 1
    if args.scene_action == "check":
        ok(f"{args.name} is a good scene")
        return 0
    if args.scene_action == "preview":
        frame = scenes.preview(scene, max(scene.min_cols, 60), scene.rows, ascii_only=args.name not in scenes.BUILTINS)
        print("\n".join((*frame.lines, frame.text)))
        return 0
    from .runtime_settings import set_value
    try:
        set_value("dashboard_scene", args.name)
    except (KeyError, OSError, ValueError) as exc:
        fail(f"{args.name} is good and NOT saved: {exc}")
        return 1
    ok(f"the dashboard draws {args.name}")
    print(dim("  in the SCENE panel; `collab layout \"restore scene\"` puts that on screen if it is hidden"))
    return 0
