#!/usr/bin/env python3
"""Every picture and clip that the pages show, each from its story, into a new dated folder; and which of them failed.

    docs/media/make/all.py --src TREE/src --head SHA [--into FOLDER] [--dry-run]

`make.sh` stops at the first story that fails, which is right for one and leaves the rest unmade for all: here each story is a run of its
own, and the end is a table. --head is what the pictures have to be of: a tree that is at another commit, or has changes of its own, is refused,
since a picture does not say what it was taken on. DOCKER names the client, as for `make.sh`.

A picture that a page shows and no story makes, and a story's picture that no page shows, are both said: the first is a page that
goes on showing an old one. LOOK AT EVERY ONE BEFORE IT IS KEPT, and at each clip to its end: this knows only that a file is there."""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
#: The whole set, as docs/screenshots.md promises.
MOST = 8 * 1024 * 1024


def made() -> dict[str, list[str]]:
    """{story: the files it makes}."""
    found = {}
    for path in sorted((HERE / "stories").glob("*.json")):
        text = path.read_text()
        files = [f"{one}.png" for one in re.findall(r'"picture"\s*:\s*"([^"]+)"', text)]
        found[path.stem] = files + ([f"{path.stem}.gif", f"{path.stem}.cast"] if json.loads(text).get("clip", True) else [])
    return found


def shown() -> dict[str, list[str]]:
    """{file in docs/media: the pages that show it}, and the older ones in assets/ under their path."""
    found: dict[str, list[str]] = {}
    for page in [ROOT / "README.md", *sorted((ROOT / "docs").rglob("*.md"))]:
        for name in re.findall(r"!\[[^\]]*\]\(([^)\s]+\.(?:png|gif))\)", page.read_text()):
            if name.startswith("http"):
                continue
            path = os.path.relpath((page.parent / name).resolve(), ROOT)
            found.setdefault(path.removeprefix("docs/media/"), []).append(str(page.relative_to(ROOT)))
    return found


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    ask.add_argument("--src", required=True, type=Path)
    ask.add_argument("--head", required=True)
    ask.add_argument("--into", type=Path, default=Path("/mnt/wsl/external/workspace/docker/tmp"))
    ask.add_argument("--hosts", type=Path, help="where the handoff's three machines come from; by itself benchmarks/hosts of that tree, if it has it")
    ask.add_argument("--dry-run", action="store_true", help="say what would be made, and of what; starts nothing")
    args = ask.parse_args()
    if args.hosts is None and (there := args.src.resolve().parent / "benchmarks" / "hosts").is_dir():
        args.hosts = there
    stories, pages = made(), shown()
    if args.hosts:
        stories["handoff"] = ["handoff.png", "handoff-back.png", "handoff.gif", "handoff.cast"]
    by_file = {name: story for story, names in stories.items() for name in names}

    tree = args.src.resolve().parent
    at = subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    changed = subprocess.run(["git", "-C", str(tree), "status", "--porcelain", "--", "src"], capture_output=True, text=True).stdout.strip()
    # ONE CHANGE IS LET BE: the number of the release that it will be, which is set on the day and stands on the first screens.
    lines = subprocess.run(["git", "-C", str(tree), "diff", "-U0", "HEAD", "--", "src"], capture_output=True, text=True).stdout
    said = [line for line in lines.splitlines() if re.match(r"[-+](?![-+])", line)]
    if changed == "M src/collab/__init__.py" and len(said) == 2 and all(re.fullmatch(r'[-+]__version__ = "[\d.]+"', line) for line in said):
        changed = ""
        print(f"it calls itself {said[1].split(chr(34))[1]}")
    if len(args.head) < 7 or not at.startswith(args.head) or changed:
        print(f"refused: {tree} is at {at[:8] or 'no commit'}{' with changes in src/' if changed else ''}, and {args.head} was asked for")
        return 2

    out = args.into / f"docs-{time.strftime('%Y%m%d-%H%M%S')}-{at[:8]}"
    print(f"of {at[:8]}, into {out}")
    failed = []
    for story, names in stories.items():
        print(f"  {story}: {', '.join(names)}", flush=True)
        if args.dry_run:
            continue
        out.mkdir(parents=True, exist_ok=True)
        with (out / f"{story}.txt").open("w") as log:
            done = subprocess.run(["sh", str(HERE / "make.sh"), str(out), story], stdout=log, stderr=subprocess.STDOUT,
                                  env={**os.environ, "COLLAB_SRC": str(args.src.resolve()), **({"COLLAB_HOSTS": str(args.hosts.resolve())} if args.hosts else {})})
        lacks = [name for name in names if not (out / name).is_file() or not (out / name).stat().st_size]
        if done.returncode or lacks:
            failed.append(story)
            print(f"    FAILED, exit {done.returncode}{', without ' + ', '.join(lacks) if lacks else ''}: {out / (story + '.txt')}")

    print("\nshown by a page, and made by no story:")
    print("\n".join(f"  {name}  ({', '.join(sorted(set(where)))})" for name, where in sorted(pages.items()) if name not in by_file) or "  none")
    print("made by a story, and shown by no page yet:")
    print("\n".join(f"  {name}  (story {story})" for name, story in sorted(by_file.items()) if name not in pages) or "  none")
    if args.dry_run:
        return 0
    size = sum((out / name).stat().st_size for name in by_file if (out / name).is_file())
    print(f"\n{size / 1e6:.1f} MB of {MOST / 1e6:.1f} at the most" + ("  – TOO MUCH" if size > MOST else ""))
    print("failed: " + (", ".join(failed) or "none") + "\nnow look at every picture, and at each clip to its end")
    return 1 if failed or size > MOST else 0


if __name__ == "__main__":
    sys.exit(main())
